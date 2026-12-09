"""
CameraTether native service entry point.

Starts three things:
  1. CameraWorker  - owns the camera, runs on its own thread (camera_worker.py)
  2. WebSocket server (127.0.0.1 only) - bridge to the browser UI (ws_server.py)
  3. A small local web server on 127.0.0.1:8766 that serves browser_ui/ and the
     photos of the current session:
        /capture/<id>/full.jpg     the camera's original JPEG, untouched
                                   (used for 100%/200% zoom and the focus checker)
        /capture/<id>/preview.jpg  upright ~2000 px preview (fit view)
        /capture/<id>/focus.json   where the camera focused (focus checker)

Run with: python3 main.py
Stop with: Ctrl+C (shuts the camera connection down cleanly).
"""
from __future__ import annotations

import asyncio
import http.server
import json
import logging
import os
import re
import signal
import socketserver
import sys
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import config
import file_manager
import raw_render
from camera_worker import CameraWorker  # noqa: F401  (TimelapseWorker is Snap's CameraWorker + hooks)
import ws_server
import snap_settings
import tl_main
import wireless as wireless_mode
from tl_worker import TimelapseWorker

log = logging.getLogger("main")
logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)

BROWSER_UI_DIR = Path(__file__).resolve().parent.parent / "browser_ui"
SESSION_NAME_FORMAT = "Snap Session %Y-%m-%d %H%M%S"


class DestinationState:
    """Holds the current capture destination folder: a fresh dated subfolder
    of config.DEFAULT_DESTINATION per session. "Start new session" in the app
    calls new_session(); the folder itself is only created when the first
    photo is saved into it."""

    def __init__(self, base: Path):
        self._base = base
        self._format = SESSION_NAME_FORMAT
        self._lock = threading.Lock()
        self._path = self._fresh_path()
        self._used = False

    def set_base(self, base: Path, name_format: str):
        """Settings > General (5.6): where new sessions go and their names. The
        session in use keeps its folder unless nothing has been saved in it yet."""
        with self._lock:
            self._base, self._format = base, name_format
            if not self._path.exists():
                self._path = self._fresh_path()

    def _fresh_path(self) -> Path:
        stamp = datetime.now().strftime(self._format)
        candidate = self._base / stamp
        n = 2
        while candidate.exists():  # two sessions started within the same second
            candidate = self._base / f"{stamp} ({n})"
            n += 1
        return candidate

    def get(self) -> Path:
        with self._lock:
            return self._path

    def set(self, new_path: Path):
        with self._lock:
            self._path = new_path

    def new_session(self) -> Path:
        with self._lock:
            fresh = self._fresh_path()
            if fresh == self._path:
                fresh = self._base / (fresh.name + " (2)")
            self._path = fresh
            return fresh


_CAPTURE_ROUTE = re.compile(r"^/capture/([0-9a-fA-F-]{36})/(full\.jpg|preview\.jpg|focus\.json)$")


def _start_static_server(directory: Path, port: int, worker: CameraWorker | None = None, timelapse=None):
    """Runs the local web server in a background thread. Deliberately not
    async -- http.server's threading server is simple, dependency-free, and
    only ever serves this one Mac's own browser."""

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(directory), **kwargs)

        def end_headers(self):
            # UI files change on every code update -- never let the browser cache
            # them (an old app.js looks exactly like "the new feature isn't there").
            # Photos are immutable per capture id, so those may be cached.
            if not getattr(self, "_cacheable", False):
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.send_header("Expires", "0")
            super().end_headers()

        def log_message(self, fmt, *args):
            log.debug("[http] " + fmt, *args)

        def _send_bytes(self, data: bytes, content_type: str, cacheable: bool):
            self._cacheable = cacheable
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if cacheable:
                self.send_header("Cache-Control", "private, max-age=86400")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # browser moved on to another shot -- fine

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/service.json":
                if ws_server.active_port is None:
                    return self.send_error(503, "Starting up")
                return self._send_bytes(json.dumps({"wsPort": ws_server.active_port}).encode(),
                                        "application/json", cacheable=False)
            if url.path == "/liveview.jpg":
                # Newest live view frame after ?after=<seq> (waits up to 1 s for
                # one). The window asks for the next frame only once it has drawn
                # this one, so frames never queue up and the picture stays current.
                if worker is None:
                    return self.send_error(404)
                try:
                    after = int(parse_qs(url.query).get("after", ["0"])[0])
                except ValueError:
                    after = 0
                got = worker.get_liveview_frame(after, 1.0)
                if got is None:
                    self._cacheable = False
                    self.send_response(204)
                    self.send_header("X-Liveview", "on" if worker.liveview_active else "off")
                    self.end_headers()
                    return
                seq, data, focus = got
                self._cacheable = False
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Frame-Seq", str(seq))
                if focus:
                    # the camera's focus point: centre x,y and size w,h in its
                    # live view coordinates W x H, and whether it's in focus
                    self.send_header("X-Focus", "%d,%d,%d,%d,%d,%d,%d" % (
                        focus["x"], focus["y"], focus["w"], focus["h"], focus["W"], focus["H"],
                        1 if focus["focused"] else 0))
                self.send_header("Access-Control-Expose-Headers", "X-Frame-Seq, X-Focus")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            tm = tl_main.FRAME_ROUTE.match(url.path) if timelapse is not None else None
            if tm:  # TimeLapse Mode: a timelapse frame
                try:
                    try:
                        max_dim = max(200, min(int(parse_qs(url.query).get("max", ["2000"])[0]), 4000))
                    except ValueError:
                        max_dim = 2000
                    data = tl_main.frame_image(timelapse, tm.group(1), tm.group(2), int(tm.group(3)), max_dim)
                    if data is None:
                        return self.send_error(404, "No such frame")
                    return self._send_bytes(data, "image/jpeg", cacheable=True)
                except Exception as e:  # noqa: BLE001
                    log.error("HTTP timelapse frame failed: %s", type(e).__name__)
                    try:
                        self.send_error(500, "Could not load that frame")
                    except Exception:
                        pass
                    return
            m = _CAPTURE_ROUTE.match(url.path)
            if not m:
                return super().do_GET()
            if worker is None:
                return self.send_error(404)
            capture_id, what = m.group(1), m.group(2)
            try:
                raw = parse_qs(url.query).get("raw", ["0"])[0] == "1"
                if raw and what == "full.jpg":
                    path = worker.get_raw_full_path(capture_id)
                    if not path:
                        return self.send_error(404, "RAW not available for that shot yet")
                    self._send_bytes(Path(path).read_bytes(), "image/jpeg", cacheable=True)
                elif raw and what == "preview.jpg":
                    data = worker.get_raw_preview_jpeg(capture_id, 2000)
                    if data is None:
                        return self.send_error(404, "RAW not available for that shot yet")
                    self._send_bytes(data, "image/jpeg", cacheable=True)
                elif what == "full.jpg":
                    path = worker.get_jpeg_path(capture_id)
                    if not path or not Path(path).exists():
                        return self.send_error(404, "No JPEG for that shot")
                    self._send_bytes(Path(path).read_bytes(), "image/jpeg", cacheable=True)
                elif what == "preview.jpg":
                    q = parse_qs(url.query)
                    try:
                        max_dim = int(q.get("max", ["2000"])[0])
                    except ValueError:
                        max_dim = 2000
                    max_dim = max(200, min(max_dim, 4000))
                    data = worker.get_preview_jpeg(capture_id, max_dim)
                    if data is None:
                        return self.send_error(404, "No JPEG for that shot")
                    self._send_bytes(data, "image/jpeg", cacheable=True)
                else:  # focus.json
                    info = worker.get_focus(capture_id)
                    if info is None:
                        return self.send_error(404, "Unknown shot")
                    self._send_bytes(json.dumps(info).encode("utf-8"), "application/json",
                                     cacheable=False)
            except Exception as e:  # noqa: BLE001 - one bad request must not kill the server
                log.error("HTTP %s failed: %r", self.path, e)
                try:
                    self.send_error(500, "Could not load that image")
                except Exception:
                    pass

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    httpd = Server((config.WS_HOST, port), Handler)
    thread = threading.Thread(target=httpd.serve_forever, name="StaticServer", daemon=True)
    thread.start()
    log.info("Browser UI available at http://%s:%d", config.WS_HOST, port)
    return httpd


async def _async_main():
    # A fresh, dated subfolder per session rather than saving loose files
    # directly in config.DEFAULT_DESTINATION -- a real session can be
    # 200+ RAW+JPEG pairs, which would be unmanageable loose on the
    # Desktop. Folder name sorts naturally by date/time.
    destination = DestinationState(config.DEFAULT_DESTINATION)
    snap_settings.load_and_apply(destination)    # 5.6 Settings (defaults = Snap as before)
    log.info("Session folder: %s", destination.get())

    orphaned = file_manager.cleanup_orphaned_temp_files(destination.get())
    if orphaned:
        log.warning(
            "Found %d incomplete transfer(s) from a previous session: %s",
            len(orphaned), ", ".join(orphaned),
        )

    raw_render.clear_cache()
    loop = asyncio.get_running_loop()
    out_queue: asyncio.Queue = asyncio.Queue()

    # Snap's camera worker, with TimeLapse Mode's hooks (they do nothing unless a
    # timelapse is running -- see tl_worker.py)
    timelapse = tl_main.make_controller(loop, out_queue)
    worker = TimelapseWorker(loop, out_queue, dest_dir_provider=destination.get, session=destination,
                             controller=timelapse)
    timelapse.attach(worker)
    # Wireless Mode: shots from an InstaTether device (does nothing until it's switched on)
    wl = wireless_mode.WirelessController(timelapse._emit_raw)
    wl.attach(worker)
    worker.listeners.append(wl)
    worker.start()
    timelapse.start()

    def to_window(ev):
        try:
            loop.call_soon_threadsafe(out_queue.put_nowait, ev)
        except RuntimeError:
            pass
    ws_server.command_hook = tl_main.make_command_hook(timelapse, worker, to_window, wl)

    static_httpd = _start_static_server(BROWSER_UI_DIR, config.HTTP_PORT, worker, timelapse)

    try:
        await ws_server.run_server(worker, out_queue)
    finally:
        timelapse.shutdown()
        wl.shutdown()
        worker.stop()
        static_httpd.shutdown()


def _watch_launcher_lifeline():
    """Shut down cleanly if the CameraTether.app launcher disappears.

    The .app launcher hands this process a pipe on stdin and never writes to
    it. If the launcher is force-quit or crashes, macOS closes that pipe, the
    read below returns, and we send ourselves the same Ctrl+C a normal quit
    sends -- so the camera session is closed properly and queued RAWs are
    still copied, instead of leaving an orphaned service holding the ports.
    Only enabled when launched by the app (not when run from Terminal).
    """
    def _wait_for_eof():
        # Raw os.read on fd 0, NOT sys.stdin: a daemon thread blocked inside
        # sys.stdin's buffered reader makes Python abort at exit ("Fatal Python
        # error: _enter_buffered_busy") -- which macOS reported as "Python quit
        # unexpectedly" every time CameraTether was quit.
        try:
            while os.read(0, 4096):
                pass
        except Exception:
            pass
        log.warning("Launcher app went away -- shutting down cleanly.")
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=_wait_for_eof, name="LauncherLifeline", daemon=True).start()


def _finish(code: int = 0):
    """Leave without Python's interpreter teardown. Everything that matters
    (camera closed, RAWs copied, files flushed) is done by now; the teardown
    itself only risks a crash in the camera library or a background thread,
    which macOS shows as "Python quit unexpectedly"."""
    try:
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(code)


def main():
    if os.environ.get("CAMERATETHER_WATCH_PARENT") == "1":
        _watch_launcher_lifeline()
    try:
        asyncio.run(_async_main())
        log.info("CameraTether closed.")
    except KeyboardInterrupt:
        log.info("Shut down (quit / Ctrl+C).")
    except Exception:
        log.exception("Camera service stopped with an error")
        _finish(1)
    _finish(0)


if __name__ == "__main__":
    main()
