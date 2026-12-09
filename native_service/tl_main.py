"""
Wiring for Snap's TimeLapse Mode (engine 4.12): the timelapse controller,
the commands it takes from the window, and the pictures of timelapse frames
for the window (/tl/<session>/<kind>/<frame>.jpg on Snap's local web server).

Snap's own commands pass through untouched, except while a timelapse is
actually taking frames: then Snap's shutter, bracket, live view, SAVE TO and
"start new session" wait (the window says so), and camera-setting changes are
queued so they land between two frames.
"""
from __future__ import annotations

import collections
import logging
import re
import threading

import orientation
import raw_preview
from timelapse import TimelapseController

log = logging.getLogger("tl_main")

FRAME_ROUTE = re.compile(r"^/tl/([0-9a-f]{6,32})/(thumb|preview|full|play)/(\d+)\.jpg$")

_BLOCKED_WHILE_RUNNING = {
    "capture": "The timelapse is taking the pictures. Pause it to take your own shot.",
    "bracket": "The timelapse is taking the pictures. Pause it to shoot a bracket.",
    "set_destination": "SAVE TO can't change while the timelapse is taking pictures. Pause it first.",
    "set_copy_raw": "That can't change while the timelapse is taking pictures. Pause it first.",
    "new_session": "Pause or stop the timelapse before starting a new Snap session.",
}


def make_controller(loop, out_queue) -> TimelapseController:
    def emit(ev: dict):
        try:
            loop.call_soon_threadsafe(out_queue.put_nowait, ev)
        except RuntimeError:
            pass  # shutting down
    return TimelapseController(emit)


def make_command_hook(ctl: TimelapseController, worker, out_queue_put, wireless=None):
    """out_queue_put(event): sends an event to the window (thread-safe)."""

    def hook(cmd: dict) -> bool:
        t = str(cmd.get("type") or "")
        if t.startswith("tl_"):
            ctl.handle(cmd)
            return True
        if t.startswith("settings_"):
            import snap_settings
            return snap_settings.handle(cmd, out_queue_put)
        if t.startswith("wl_") and wireless is not None:
            wireless.handle(cmd)
            return True
        if t == "quit_app":
            ctl.shutdown()
            if wireless is not None:
                wireless.shutdown()
            return False                      # Snap quits the usual way
        if not ctl.running():
            return False                      # Snap's own handling, unchanged
        if t in _BLOCKED_WHILE_RUNNING:
            out_queue_put({"type": "notice", "message": _BLOCKED_WHILE_RUNNING[t]})
            if t in ("set_destination", "set_copy_raw"):
                worker.submit({"type": "get_status"})
                out_queue_put({"type": "destination", "mode": worker.destination, "ok": True, "detail": ""})
            return True
        if t == "liveview" and cmd.get("on"):
            out_queue_put({"type": "notice", "message": "Live view waits while the timelapse is taking pictures. "
                                                        "Pause it first."})
            return True
        if t == "set_camera_setting":
            ctl.handle({"type": "tl_set_setting", "name": cmd.get("name"), "value": cmd.get("value")})
            return True
        return False

    return hook


class _LRU:
    def __init__(self, n):
        self.n = n
        self.d = collections.OrderedDict()
        self.lock = threading.Lock()

    def get(self, k):
        with self.lock:
            v = self.d.get(k)
            if v is not None:
                self.d.move_to_end(k)
            return v

    def put(self, k, v):
        with self.lock:
            self.d[k] = v
            self.d.move_to_end(k)
            while len(self.d) > self.n:
                self.d.popitem(last=False)


_previews = _LRU(40)


def frame_image(ctl: TimelapseController, sid: str, kind: str, n: int, max_dim: int) -> bytes | None:
    s = ctl.session_by_sid(sid)
    if s is None:
        return None
    if kind == "thumb":
        p = s.ensure_thumb(n)
        return p.read_bytes() if p else None
    if kind == "play":
        p = s.ensure_play(n)
        return p.read_bytes() if p else None
    rec = s.frame(n)
    if rec is None:
        return None
    src = None
    if rec.get("jpeg") and (s.folder / rec["jpeg"]).exists():
        if kind == "full":
            return (s.folder / rec["jpeg"]).read_bytes()
        src = (s.folder / rec["jpeg"]).read_bytes()
    elif rec.get("raw") and (s.folder / rec["raw"]).exists():
        src = raw_preview.preview_jpeg_from_file(s.folder / rec["raw"])
        if kind == "full":
            return src
    if src is None:
        return None
    key = (sid, n, max_dim)
    hit = _previews.get(key)
    if hit is not None:
        return hit
    out = orientation.render_oriented_preview_jpeg(src, max_dimension=max_dim, quality=88)
    _previews.put(key, out)
    return out
