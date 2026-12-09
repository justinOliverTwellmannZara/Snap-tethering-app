"""
Snap's Wireless Mode (engine 4.13): shots from an InstaTether device.

InstaTether (the small computer on the camera: gphoto2 + Flask + Socket.IO,
port 8000) is used exactly as its own browser page uses it -- nothing on the
device changes:
  GET /                      starts its tethering + folder watch, lists its shots
  Socket.IO "new_image"      a new shot   -> GET /images/<name> (the full JPEG)
  Socket.IO "star_get"       a shot's star / select (✓) state, sent to everyone
  emit star_toggle / check_toggle / star_get   (what its page does on a tap)
  GET /static/stars.txt, /static/selects.txt   the marks so far

Each shot then goes through Snap's own path for a shot that just came off the
camera (CameraWorker._submit_for_preview): saved in Snap's session folder
under the camera's file name, preview + thumbnail, filmstrip, focus check,
ratings -- as if the camera were on the cable.

Marks: a Snap rating of 1-4 stars the shot on the device, 0 un-stars it; a star
or ✓ set on the device (iPad) gives the shot 1 star in Snap if it had none,
and an un-star there clears it. ✓ (select) is shown on Snap's thumbnails and
toggled with X. Both directions can be switched off.

It also knows TetherGallery (the device's newer app, "TG"): no Socket.IO;
its page asks GET cgi-bin/get_images.py?id=<last shot number> every 1/4 s
(empty = nothing new, else an HTML snippet per shot: indexNumber, fname,
like = like|reject|neutral, img_path), shows images/<fname>, and sends
cgi-bin/do_commands.py?command=like_add|reject_add&file=<fname> (toggles),
command=camera (camera name or "nocamera"), command=clear (its Cmd+U) and
command=reload (sent each time its page loads: its Cmd+R). Snap does the same.
Like <-> 1 star in Snap (and a ✓ on the thumbnail); Reject shows a red ✗.

Nothing runs unless Wireless Mode is on.
"""
from __future__ import annotations

import html
import json
import logging
import os
import queue
import re
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import tl_config
from tl_names import NoNames

log = logging.getLogger("wireless")
log.addFilter(NoNames())

DEFAULT_PORT = 8000
# Stars / Likes stay in Snap (5.6): the camera shoots to its card, so the
# device's marks are of no use. The two-way sync code is kept, switched off.
MARK_SYNC = False
PREFS_PATH = tl_config.SUPPORT_DIR.parent / "Wireless" / "prefs.json"
IMAGE_EXT = (".jpg", ".jpeg")
RECONNECT_SEC = 3.0
TG_POLL_SEC = 0.25          # TetherGallery: how often to ask for new shots (Settings > Wireless)
BATTERY_CHECK_SEC = 30.0
# Where a device might publish its battery (read-only GETs; the first that
# answers with a level is used). TetherGallery / InstaTether themselves have none.
BATTERY_PATHS = ("/battery", "/battery.txt", "/battery.json", "/cgi-bin/battery.py", "/api/battery",
                 "/cgi-bin/do_commands.py?command=battery", "/status.json")
HTTP_TIMEOUT = 8.0


# ====================================================================== talking to the device

# The device is on the local network: never through a proxy. (On a Mac, Python
# otherwise follows the system's proxy settings -- a work proxy then answers
# with its own page instead of the device's, while Safari goes direct.)
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Snap/5 (InstaTether)", "Accept": "*/*"}


def _open(url: str, timeout: float, data: bytes | None = None, headers: dict | None = None):
    h = dict(_HEADERS)
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
    return _OPENER.open(req, timeout=timeout)


# ====================================================================== Socket.IO (Engine.IO 4) client

class SocketIO:
    """Just enough of a Socket.IO v5 client (Engine.IO 4) for InstaTether's
    Flask-SocketIO server: WebSocket transport, default namespace, events,
    ping/pong. Falls back to HTTP long-polling if the WebSocket is refused."""

    def __init__(self, host: str, port: int, on_event, on_close):
        self.host, self.port = host, port
        self.on_event = on_event          # (name, data) -> None
        self.on_close = on_close          # (reason) -> None
        self._ws = None
        self._sid = None
        self._send_lock = threading.Lock()
        self._closed = threading.Event()
        self._transport = ""

    # ---- connect
    def connect(self):
        try:
            self._connect_ws()
            self._transport = "websocket"
        except Exception as e:  # noqa: BLE001
            log.info("WebSocket to the device refused (%s) -- using long-polling", type(e).__name__)
            self._connect_polling()
            self._transport = "polling"
        return self._transport

    def _connect_ws(self):
        from websockets.sync.client import connect
        url = f"ws://{self.host}:{self.port}/socket.io/?EIO=4&transport=websocket"
        ws = connect(url, open_timeout=HTTP_TIMEOUT, close_timeout=2, max_size=None, proxy=None)
        first = ws.recv(timeout=HTTP_TIMEOUT)
        if not str(first).startswith("0"):
            ws.close()
            raise ConnectionError("not an Engine.IO server")
        self._ws = ws
        ws.send("40")
        t0 = time.time()
        while time.time() - t0 < HTTP_TIMEOUT:
            m = str(ws.recv(timeout=HTTP_TIMEOUT))
            if m.startswith("40"):
                break
            if m.startswith("44"):
                raise ConnectionError("the device refused the connection")
            if m == "2":
                ws.send("3")
        threading.Thread(target=self._ws_reader, name="wireless-ws", daemon=True).start()

    def _ws_reader(self):
        reason = "closed"
        try:
            while not self._closed.is_set():
                m = self._ws.recv()
                self._packet(str(m))
        except Exception as e:  # noqa: BLE001
            reason = type(e).__name__
        finally:
            if not self._closed.is_set():
                self._closed.set()
                self.on_close(reason)

    # ---- long-polling fallback
    def _poll_url(self):
        q = {"EIO": "4", "transport": "polling", "t": str(time.time())}
        if self._sid:
            q["sid"] = self._sid
        return f"http://{self.host}:{self.port}/socket.io/?" + urllib.parse.urlencode(q)

    def _connect_polling(self):
        with _open(self._poll_url(), HTTP_TIMEOUT) as r:
            body = r.read().decode("utf-8", "replace")
        first = body.split("\x1e")[0]
        if not first.startswith("0"):
            raise ConnectionError("not an Engine.IO server")
        self._sid = json.loads(first[1:])["sid"]
        self._post("40")
        threading.Thread(target=self._poll_reader, name="wireless-poll", daemon=True).start()

    def _post(self, payload: str):
        with _open(self._poll_url(), HTTP_TIMEOUT, data=payload.encode("utf-8"),
                   headers={"Content-Type": "text/plain;charset=UTF-8"}) as r:
            r.read()

    def _poll_reader(self):
        reason = "closed"
        try:
            while not self._closed.is_set():
                with _open(self._poll_url(), 60) as r:
                    body = r.read().decode("utf-8", "replace")
                for m in body.split("\x1e"):
                    if m:
                        self._packet(m)
        except Exception as e:  # noqa: BLE001
            reason = type(e).__name__
        finally:
            if not self._closed.is_set():
                self._closed.set()
                self.on_close(reason)

    # ---- packets
    def _packet(self, m: str):
        if m == "2":                      # ping -> pong
            self._raw_send("3")
        elif m.startswith("1"):           # engine close
            raise ConnectionError("device closed the connection")
        elif m.startswith("42"):          # event
            try:
                arr = json.loads(m[2:])
            except ValueError:
                return
            if isinstance(arr, list) and arr:
                try:
                    self.on_event(str(arr[0]), arr[1] if len(arr) > 1 else None)
                except Exception:
                    log.error("wireless event handler failed:\n%s", traceback.format_exc())
        elif m.startswith("41"):
            raise ConnectionError("namespace closed")

    def _raw_send(self, payload: str):
        with self._send_lock:
            if self._transport == "polling" or (self._ws is None and self._sid):
                self._post(payload)
            elif self._ws is not None:
                self._ws.send(payload)

    def emit(self, name: str, data=None):
        pkt = [name] if data is None else [name, data]
        try:
            self._raw_send("42" + json.dumps(pkt))
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("couldn't send to the device (%s)", type(e).__name__)
            return False

    def close(self):
        self._closed.set()
        try:
            if self._ws is not None:
                self._ws.close()
        except Exception:
            pass


COMMON_PORTS = (8000, 80, 5000, 8080, 8888, 3000)


class DeviceNotFound(Exception):
    def __init__(self, host, notes):
        super().__init__("; ".join(notes))
        self.host, self.notes = host, notes


def parse_address(text: str):
    """'192.168.1.5', 'http://192.168.1.5:8000/', 'instatether.local:5000/x'
    (pasted from the iPad's address bar) -> (host, port or None)."""
    t = text.strip()
    if not t:
        return "", None
    if "://" not in t:
        t = "http://" + t
    try:
        u = urllib.parse.urlsplit(t)
        return (u.hostname or "").strip(), u.port
    except ValueError:
        return "", None


_FILE_RE = re.compile(r"[^\s/\\'\"]+\.(?:jpe?g|nef|nrw|cr2|cr3|arw|dng|tiff?|png|heic|mov|mp4)\b", re.I)
_TAG_RE = re.compile(r"<[a-zA-Z][^>]*>")
_ATTR_RE = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*("([^"]*)"|'([^']*)'|([^\s>]+))""")


def _looks_like_tethergallery(page: str) -> bool:
    return "cgi-bin/get_images.py" in page or "<title>TetherGallery</title>" in page


def parse_tg_items(fragment: str) -> dict:
    """TetherGallery's snippet(s) -> {index: {"name", "path", "like"}}. The
    attributes may sit on different tags of one shot (box, link, img)."""
    raw: dict = {}
    for tag in _TAG_RE.findall(fragment or ""):
        attrs = {}
        for m in _ATTR_RE.finditer(tag):
            v = m.group(3) if m.group(3) is not None else (m.group(4) if m.group(4) is not None else m.group(5))
            attrs[m.group(1).lower()] = html.unescape(v or "")
        idx = attrs.get("indexnumber", "")
        if not idx.isdigit():
            continue
        d = raw.setdefault(int(idx), {})
        for k in ("fname", "like", "img_path", "alt"):
            if attrs.get(k) and k not in d:
                d[k] = attrs[k]
    items = {}
    for idx, d in raw.items():
        path = (d.get("img_path") or "").lstrip("./")
        name = d.get("fname") or d.get("alt") or (path.rsplit("/", 1)[-1] if path else "")
        if not name:
            continue
        if not path or path.startswith("resources/"):
            path = "images/" + name
        items[idx] = {"name": name, "path": path, "like": (d.get("like") or "neutral").lower()}
    return items


def parse_battery(text: str, bare_ok: bool = True):
    """A battery level from whatever a device says: '87', '87%', '3.92V',
    {"battery": 87}, {"percent": .., "voltage": ..}. None if it isn't one.
    Voltage alone: a single 3.7 V lithium-ion cell (4.2 V full, 3.3 V empty).
    bare_ok=False: a plain number (no %, V or name) isn't trusted -- a command
    script may answer anything it doesn't know with a status code like 0 or 1."""
    t = (text or "").strip()
    if not t or len(t) > 2000 or "<html" in t.lower():
        return None
    pct = volts = None
    try:
        d = json.loads(t)
        if isinstance(d, (int, float)) and not isinstance(d, bool):
            if not bare_ok:
                return None
            pct = float(d)
        elif isinstance(d, dict):
            for k, v in d.items():
                kl = str(k).lower()
                if isinstance(v, (int, float)):
                    if kl in ("battery", "percent", "percentage", "capacity", "level", "charge", "soc"):
                        pct = float(v)
                    elif kl in ("voltage", "volts", "vbat", "battery_voltage"):
                        volts = float(v) / (1000.0 if v > 100 else 1.0)
    except ValueError:
        m = re.fullmatch(r"\s*(\d{1,3}(?:\.\d+)?)\s*(%?)\s*", t)
        if m and (bare_ok or m.group(2)):
            pct = float(m.group(1))
        m = re.search(r"(\d(?:\.\d+)?)\s*[vV]\b", t)
        if m:
            volts = float(m.group(1))
    if pct is not None and 0 <= pct <= 100:
        out = {"percent": round(pct)}
        if volts:
            out["volts"] = round(volts, 2)
        return out
    if volts is not None and 2.5 <= volts <= 4.5:
        curve = [(4.20, 100), (4.10, 90), (4.00, 80), (3.92, 70), (3.86, 60), (3.80, 50), (3.75, 40),
                 (3.70, 30), (3.65, 20), (3.55, 10), (3.40, 5), (3.30, 0)]
        p = 0
        for (v1, p1), (v2, p2) in zip(curve, curve[1:]):
            if volts >= v1:
                p = p1
                break
            if v2 <= volts < v1:
                p = p2 + (p1 - p2) * (volts - v2) / (v1 - v2)
                break
        if volts >= 4.20:
            p = 100
        return {"percent": round(p), "volts": round(volts, 2), "estimated": True}
    return None


def _looks_like_instatether(page: str) -> bool:
    return any(k in page for k in ("film-strip", "gphoto2_output", "star_toggle", "/thumbnails/", "/images/"))


def _describe_page(body: str, host: str, port: int, final_url: str, eio: str) -> str:
    """What answered instead of InstaTether, for the report (no file names)."""
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    title = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()[:60] if m else "no title"
    bits = [f'page titled "{title}"', f"{len(body):,} characters"]
    try:
        fu = urllib.parse.urlsplit(final_url)
        if final_url and (fu.hostname != host or (fu.port or 80) != port or fu.path not in ("", "/")):
            bits.append(f"redirected to {fu.hostname}:{fu.port or 80}{fu.path[:30]}")
    except ValueError:
        pass
    bits.append("mentions socket.io" if "socket.io" in body else "no socket.io")
    bits.append(f"socket.io address: {eio}")
    return ", ".join(bits)


def _explain(e: Exception, host: str, port: int):
    """A connection failure in plain words, and a short code for the log."""
    if isinstance(e, DeviceNotFound):
        tried = "; ".join(e.notes)
        if len(e.notes) == 1 and e.notes[0].split(": ", 1)[-1] in ("name not found", "no route / blocked",
                                                                   "no network", "timed out"):
            return _explain_kind(e.notes[0].split(": ", 1)[-1], host, port), e.notes[0].split(": ", 1)[-1]
        return (f"InstaTether wasn't found at {host}. Tried {tried}. Type the address exactly as it is in the "
                "iPad's address bar, including the :number after it.", "not found: " + tried)
    import errno
    import socket
    err = e
    while getattr(err, "reason", None) is not None and isinstance(err.reason, BaseException):
        err = err.reason      # urllib wraps the real error
    no = getattr(err, "errno", None)
    code = getattr(err, "code", None)
    if isinstance(code, int):
        return (f"The device answered, but with an error (HTTP {code}). Its own page may be broken: "
                "open it on the iPad and reload. Details are under DEVICE MESSAGES.", f"HTTP {code}")
    if isinstance(err, socket.gaierror) or "Name or service not known" in str(err) or "nodename" in str(err):
        return (f"“{host}” wasn't found on the network. Check the name, or type the device's IP address "
                "(on the device: hostname -I).", "name not found")
    if no in (errno.EHOSTUNREACH, 65) or "No route to host" in str(err):
        return ("macOS is blocking Snap from the local network: System Settings > Privacy & Security > "
                "Local Network > turn Snap on (if Snap isn't listed, quit and reopen Snap, then CONNECT; "
                "macOS asks once). If it's on, the device may be on another network.", "no route / blocked")
    if no in (errno.ECONNREFUSED, 61):
        return (f"The device answered but nothing is listening on port {port}: is InstaTether running on it?",
                "refused")
    if isinstance(err, (socket.timeout, TimeoutError)) or "timed out" in str(err):
        return (f"No answer from {host}: wrong address, or this Mac isn't on the same network as the device.",
                "timed out")
    if no in (errno.ENETUNREACH, 51, errno.EHOSTDOWN, 64):
        return ("This Mac has no network path to the device (Wi-Fi off, or a different network).", "no network")
    return (f"Can't reach {host}:{port} ({type(err).__name__}). Is the device on, and this Mac on the same Wi-Fi?",
            type(err).__name__)


def _explain_kind(kind: str, host: str, port: int) -> str:
    return {
        "name not found": f"“{host}” wasn't found on the network. Check the name, or type the device's IP address.",
        "no route / blocked": ("macOS is blocking Snap from the local network: System Settings > Privacy & Security > "
                               "Local Network > turn Snap on. If it's on, the device may be on another network."),
        "no network": "This Mac has no network path to the device (Wi-Fi off, or a different network).",
        "timed out": f"No answer from {host}: wrong address, or this Mac isn't on the same network as the device.",
    }.get(kind, f"Can't reach {host}.")


# ====================================================================== the controller

def _load_prefs() -> dict:
    p = {"host": "", "port": DEFAULT_PORT, "sendRatings": False, "takeStars": False, "recent": [],
         "autoConnect": True,        # Wireless Mode on -> straight back to the last device
         "earlier": "offer"}         # shots already on the device: offer | all | none
    p["sendRatings"] = p["takeStars"] = MARK_SYNC and bool(p.get("sendRatings"))
    try:
        p.update(json.loads(PREFS_PATH.read_text()))
    except (OSError, ValueError):
        pass
    return p


def _save_prefs(p: dict):
    try:
        PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PREFS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(p, indent=1))
        os.replace(tmp, PREFS_PATH)
    except OSError as e:
        log.warning("couldn't save Wireless prefs (%s)", type(e).__name__)


# its film strip: <img src="/thumbnails/NAME" alt="NAME" data-image="/images/NAME">
# (the page's script has a ${newImage} template too -- not a shot)
_IMG_RE = re.compile(r'src="/thumbnails/[^"]+"\s+alt="[^"]*"\s+data-image="/images/([^"$]+)"')
# any other page layout: every /images/NAME.jpg it mentions
_ANY_IMG_RE = re.compile(r'/images/([^"\'?#<>\s$/]+\.(?:jpe?g|JPE?G))')


class WirelessController:
    def __init__(self, emit):
        self._emit_raw = emit                # -> the window (thread-safe)
        self.worker = None
        self.prefs = _load_prefs()
        self.mode_on = False
        self.state = "off"                   # off | connecting | connected | waiting (retrying) | error
        self.message = ""
        self.transport = ""
        self._lock = threading.RLock()
        self._sio: SocketIO | None = None
        self._run_id = 0
        self._want = False
        self._dl_queue: queue.Queue = queue.Queue()
        self._device_files: list[str] = []   # shots on the device (its order)
        self._seen: set[str] = set()         # device names already here, or there before we connected
        self._earlier: list[str] = []        # on the device before we connected (offered, not imported)
        self._session_key = None             # host:port the seen-set belongs to
        self.received = 0
        self.failed = 0
        self._name_for: dict[str, str] = {}      # device file name -> Snap base name
        self._dev_for_base: dict[str, str] = {}  # Snap base name -> device file name
        self._cap_for_dev: dict[str, str] = {}   # device file name -> Snap capture id
        self._dev_for_cap: dict[str, str] = {}
        self._marks: dict[str, dict] = {}        # device file name -> {star, check}
        self._ratings: dict[str, int] = {}       # capture id -> Snap rating
        self._pending_bases: set[str] = set()     # handed to Snap, not registered yet
        self._settling = False                    # listing the device: new_image events wait
        self._buffered: list[str] = []
        self._erasing = False                     # clearing the device for a new session
        self._path_for: dict[str, str] = {}       # TetherGallery: device name -> its image path
        self.kind = "InstaTether"
        self._camera = None
        self._tg_last = 0                         # TetherGallery: highest shot number seen
        self._tg_relist = False                   # its numbering starts over (after clear)
        self._tg_list_due = False                 # re-read its list now (after a mark)
        self._tg_pending = 0                      # marks sent, not answered yet
        self._tg_cmd_lock = threading.Lock()
        self._battery = None          # {"percent": n, "volts": v} if the device publishes one
        self._battery_path = None
        self._battery_probed = False
        self._last_heard = None
        threading.Thread(target=self._battery_loop, name="wireless-battery", daemon=True).start()
        self._log: list[str] = []
        self._last_ftp = None
        threading.Thread(target=self._downloader, name="wireless-dl", daemon=True).start()

    def attach(self, worker):
        self.worker = worker

    # ------------------------------------------------------------ window
    def _emit(self, ev: dict, force=False):
        if not self.mode_on and not force:
            return
        ev.setdefault("ts", time.time())
        self._emit_raw(ev)

    def _state_dict(self) -> dict:
        return {"type": "wl_state", "mode": self.mode_on, "state": self.state, "message": self.message,
                "host": self.prefs.get("host", ""), "port": self.prefs.get("port", DEFAULT_PORT),
                "transport": self.transport, "onDevice": len(self._device_files), "received": self.received,
                "failed": self.failed, "earlier": len(self._earlier), "queued": self._dl_queue.qsize(),
                "ftp": self._last_ftp, "erasing": self._erasing,
                "kind": getattr(self, "kind", "InstaTether"), "camera": getattr(self, "_camera", None),
                "battery": self._battery, "batterySource": bool(self._battery_path), "now": time.time(),
                "lastHeard": self._last_heard,
                "log": self._log[-40:],
                "prefs": {k: self.prefs.get(k) for k in ("host", "port", "portGiven", "recent", "autoConnect",
                                                         "earlier")}}

    def _emit_state(self):
        self._emit(self._state_dict())

    def _emit_marks(self):
        if not MARK_SYNC:
            self._emit({"type": "wl_marks", "marks": {}, "shots": list(self._dev_for_cap.keys())})
            return
        marks = {}
        for dev, m in self._marks.items():
            cid = self._cap_for_dev.get(dev)
            if cid and (m.get("star") or m.get("check") or m.get("reject")):
                marks[cid] = {"star": bool(m.get("star")), "check": bool(m.get("check")),
                              "reject": bool(m.get("reject"))}
        self._emit({"type": "wl_marks", "marks": marks, "shots": list(self._dev_for_cap.keys())})

    def _add_log(self, text: str):
        text = re.sub(r"<[^>]+>", "", html.unescape(str(text))).strip()
        # device messages may name files: no file names in logs / reports
        text = _FILE_RE.sub("[file name]", text)
        if not text:
            return
        self._log.append(time.strftime("%H:%M:%S ") + text[:200])
        del self._log[:-40]
        self._emit({"type": "wl_log", "lines": self._log[-12:]})

    # ------------------------------------------------------------ commands from the window
    def handle(self, cmd: dict):
        t = cmd.get("type")
        with self._lock:
            if t == "wl_mode":
                self.mode_on = bool(cmd.get("on"))
                log.info("Wireless Mode %s", "on" if self.mode_on else "off")
                if not self.mode_on:
                    self._disconnect("Wireless Mode off")
                    self.state = "off"
                    self.message = ""
                elif self.prefs.get("host") and not self._want and self.prefs.get("autoConnect", True):
                    # straight back to the device used last time
                    self._start(self.prefs["host"], int(self.prefs.get("port") or DEFAULT_PORT))
                self._emit_state(); self._emit_marks()
            elif t == "wl_status_any":      # Settings > Wireless, even with the mode off
                self._emit(self._state_dict(), force=True)
            elif t == "wl_status":
                self._emit_state(); self._emit_marks()
                self._emit({"type": "wl_log", "lines": self._log[-12:]})
            elif t == "wl_set_prefs":
                p = cmd.get("prefs") or {}
                for k in ("sendRatings", "takeStars"):
                    if k in p:
                        self.prefs[k] = MARK_SYNC and bool(p[k])
                if "autoConnect" in p:
                    self.prefs["autoConnect"] = bool(p["autoConnect"])
                if p.get("earlier") in ("offer", "all", "none"):
                    self.prefs["earlier"] = p["earlier"]
                if "clearRecent" in p:
                    self.prefs["recent"] = []
                _save_prefs(self.prefs)
                self._emit_state()
            elif t == "wl_connect":
                host, port = parse_address(str(cmd.get("host") or ""))
                if not host:
                    self.message = "Type the device's address (for example instatether.local or 192.168.1.50)."
                    self.state = "error"
                    self._emit_state()
                    return
                if host != self.prefs.get("host") or port is not None:
                    self.prefs["port"] = port or DEFAULT_PORT
                self.prefs["host"], self.prefs["portGiven"] = host, port is not None
                typed = f"{host}:{port}" if port else host
                rec = [h for h in self.prefs.get("recent", []) if h != typed]
                self.prefs["recent"] = ([typed] + rec)[:6]
                _save_prefs(self.prefs)
                self._start(host, int(self.prefs["port"]))
            elif t == "wl_disconnect":
                self._disconnect("Disconnected")
                self.state = "off"
                self.message = "Not connected."
                self._emit_state()
            elif t == "wl_import_earlier":
                n = len(self._earlier)
                for name in self._earlier:
                    self._queue(name)
                self._earlier = []
                self._add_log(f"Bringing in {n} earlier shots")
                self._emit_state()
            elif t in ("wl_toggle_select", "wl_toggle_reject") and getattr(self, "kind", "") == "TetherGallery":
                dev = self._dev_for_cap.get(str(cmd.get("captureId")))
                if not dev:
                    self._emit({"type": "notice", "message": "That shot isn't on the wireless device."})
                elif self.state != "connected":
                    self._emit({"type": "notice", "message": "Not connected to the device."})
                else:
                    which = "like_add" if t == "wl_toggle_select" else "reject_add"
                    m = self._marks.setdefault(dev, {})
                    if which == "like_add":
                        m["star"] = m["check"] = not m.get("check")
                        if m["check"]:
                            m["reject"] = False
                    else:
                        m["reject"] = not m.get("reject")
                        if m["reject"]:
                            m["star"] = m["check"] = False
                    self._emit_marks()
                    self._marks_to_snap(dev)
                    self._tg_command(which, dev)
            elif t == "wl_toggle_select":
                dev = self._dev_for_cap.get(str(cmd.get("captureId")))
                if dev and self._sio:
                    self._sio.emit("check_toggle", dev)
                    self._sio.emit("star_get", dev)
                elif dev:
                    self._emit({"type": "notice", "message": "Marks can't be sent to the device without its live "
                                                             "connection (see the Wireless pane)."})
                elif not dev:
                    self._emit({"type": "notice", "message": "That shot didn't come from the wireless device."})
            elif t == "wl_erase_device" and getattr(self, "kind", "") == "TetherGallery":
                if self.state != "connected" or self._erasing:
                    return
                self._erasing = True
                self._add_log("Clearing the device for a new session…")
                self._emit_state()
                threading.Thread(target=self._tg_clear, name="wireless-erase", daemon=True).start()
            elif t == "wl_erase_device":
                if not self._sio or self.state != "connected":
                    self._emit({"type": "notice", "message": "Not connected to the device." if self.state != "connected"
                                else "Clearing needs the device's live connection, which isn't working for Snap."})
                    return
                if self._erasing:
                    return
                self._erasing = True
                self._add_log("Clearing the device for a new session…")
                self._emit_state()
                threading.Thread(target=self._erase_device, args=(self._sio,), name="wireless-erase",
                                 daemon=True).start()
            elif t == "wl_toggle_star":
                dev = self._dev_for_cap.get(str(cmd.get("captureId")))
                if dev and self._sio:
                    self._sio.emit("star_toggle", dev)
                    self._sio.emit("star_get", dev)

    def shutdown(self):
        with self._lock:
            self._disconnect("Snap quitting")
        self._dl_queue.put(None)

    # ------------------------------------------------------------ connection
    def _start(self, host: str, port: int):
        self._disconnect("Reconnecting")
        self._want = True
        self._run_id += 1
        key = host                       # (the port may still be looked for)
        if key != self._session_key:     # a different device: start a fresh list
            self._session_key = key
            self._battery, self._battery_path, self._battery_probed = None, None, False
            self._seen = set()
            self._earlier = []
            self._first_listing = True
        self.state, self.message = "connecting", f"Connecting to {host}…"
        self._emit_state()
        threading.Thread(target=self._run, args=(self._run_id, host, port), name="wireless", daemon=True).start()

    def _disconnect(self, why: str):
        self._want = False
        self._run_id += 1
        s, self._sio = self._sio, None
        if s is not None:
            s.close()
            log.info("wireless: disconnected (%s)", why)

    def _run(self, run_id: int, host: str, port: int):
        attempt = 0
        while True:
            with self._lock:
                if run_id != self._run_id or not self._want:
                    return
            closed = threading.Event()
            try:
                port = self._find_port(host, port)
                self.kind = getattr(self, "_found_kind", "InstaTether")
                if self.kind == "TetherGallery":
                    self._tg_session(run_id, host, port)     # returns when the device is lost
                    attempt = 0
                    with self._lock:
                        if run_id != self._run_id:
                            return
                        self.state = "waiting"
                        self.message = "Lost the device — trying again…"
                        self._add_log("Connection lost — reconnecting")
                        log.info("wireless: connection lost, retrying")
                        self._emit_state()
                    time.sleep(RECONNECT_SEC)
                    continue
                page_err = None
                try:
                    self._fetch_listing(host, port)     # wakes the device's folder watch (like its page)
                except urllib.error.HTTPError as e:
                    page_err = e                         # its page is broken -- see below
                with self._lock:
                    self._settling, self._buffered = True, []
                sio = SocketIO(host, port, self._on_device_event, lambda reason: closed.set())
                try:
                    transport = sio.connect()
                except Exception as e:  # noqa: BLE001
                    # its live connection doesn't work for Snap: fall back to reading
                    # its page every 1.5 s (new shots a little later; stars only one way)
                    if page_err is not None:
                        raise
                    sio = None
                    transport = "page check"
                    self._add_log(f"The device's live connection didn't answer ({type(e).__name__}); "
                                  "checking its page for new shots every 1.5 s instead")
                    log.info("wireless: live connection failed (%s), using page checks", type(e).__name__)
                if page_err is not None and sio is not None:
                    # Its page fails (HTTP 500) while its star / select list files are
                    # missing -- after its own "Remove Stars". Put them back (empty, with
                    # its own commands), then its page loads and its folder watch starts.
                    self._add_log(f"The device's page gives an error (HTTP {page_err.code}) — repairing its star lists")
                    log.info("wireless: device page error %s, repairing its star list files", page_err.code)
                    self._repair_mark_files(sio, host, port)
                    try:
                        self._fetch_listing(host, port)  # now it loads: wakes its folder watch
                    except Exception:
                        pass
                # A device that just started announces its old shots once its folder
                # watch is up (after the first page load): list again after that.
                time.sleep(1.5)
                try:
                    files, stars, selects = self._fetch_listing(host, port)
                except urllib.error.HTTPError as e:
                    # still broken: shots still arrive (if its folder watch runs), but
                    # what's already on it can't be listed
                    files, stars, selects = None, set(), set()
                    self._add_log(f"The device's page still gives an error (HTTP {e.code}); new shots still come in, "
                                  "but its earlier shots can't be listed")
                    log.info("wireless: device page still failing (%s)", e.code)
                with self._lock:
                    if run_id != self._run_id:
                        if sio is not None:
                            sio.close()
                        return
                    self._sio = sio
                    self.transport = transport
                    self.state = "connected"
                    attempt = 0
                    self._settling = False
                    self._took_listing(files, stars, selects)
                    for fn in self._buffered:          # announced while listing: new unless listed
                        if fn not in self._seen:
                            self._queue(fn)
                    self._buffered = []
                    self.message = f"Connected to {host}." if sio is not None else (
                        f"Connected to {host}, checking its page every 1.5 s (its live connection didn't work "
                        "for Snap). Shots come in; stars and selects only come from the device.")
                    n_files = len(files or [])
                    log.info("wireless: connected (%s), %d shots on the device", transport, n_files)
                    self._add_log(f"Connected ({transport}) — {n_files} shots on the device")
                    self._emit_state()
                    self._emit_marks()
                    for name in files or []:   # ask the device for each shot's marks we care about
                        if name in self._cap_for_dev and sio is not None:
                            sio.emit("star_get", name)
                if sio is not None:
                    closed.wait()
                else:
                    self._page_watch(run_id, host, port)
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._sio = None
                    self.state = "waiting"
                    self.message = "Lost the device — trying again…"
                    self._add_log("Connection lost — reconnecting")
                    log.info("wireless: connection lost, retrying")
                    self._emit_state()
            except Exception as e:  # noqa: BLE001
                attempt += 1
                why, kind = _explain(e, host, port)
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self.state = "waiting" if attempt > 1 or self.received else "error"
                    self.message = why + " Trying again every few seconds."
                    if attempt == 1 or kind != getattr(self, "_last_kind", None):
                        log.info("wireless: can't reach the device (%s)", kind)
                        self._add_log(f"Can't reach the device ({kind})")
                    self._last_kind = kind
                    self._emit_state()
            time.sleep(min(RECONNECT_SEC * max(1, attempt), 15))

    def _page_watch(self, run_id: int, host: str, port: int):
        """No live connection: read the device's page (and its star / select
        lists) every 1.5 s. Returns when the device stops answering."""
        fails = 0
        while True:
            time.sleep(1.5)
            with self._lock:
                if run_id != self._run_id or not self._want:
                    return
            try:
                files, stars, selects = self._fetch_listing(host, port)
                fails = 0
            except Exception:
                fails += 1
                if fails >= 3:
                    return
                continue
            with self._lock:
                if run_id != self._run_id:
                    return
                changed = False
                for fn in files:
                    if fn not in self._device_files:
                        self._device_files.append(fn)
                        changed = True
                    if fn not in self._seen:
                        self._queue(fn)
                for fn in files:
                    m = self._marks.setdefault(fn, {})
                    new = (fn in stars, fn in selects)
                    if (bool(m.get("star")), bool(m.get("check"))) != new:
                        m["star"], m["check"] = new
                        changed = True
                        self._marks_to_snap(fn)
                if changed:
                    self._emit_marks()
                    self._emit_state()

    # ------------------------------------------------------------ TetherGallery
    def _tg_list(self, host, port) -> dict:
        body = self._http(host, port, "/cgi-bin/get_images.py", timeout=10).decode("utf-8", "replace")
        return parse_tg_items(body)

    def _tg_apply_list(self, items: dict, first: bool):
        """A full list from the device: what's there, and its Likes / Rejects."""
        files = [items[i]["name"] for i in sorted(items)]
        for i in items:
            self._path_for[items[i]["name"]] = items[i]["path"]
        before = {k: dict(v) for k, v in self._marks.items()}
        self._took_listing(files, set(), set())
        changed = False
        for it in items.values():
            m = self._marks.setdefault(it["name"], {})
            liked, rejected = it["like"] == "like", it["like"] == "reject"
            m["star"] = m["check"] = liked
            m["reject"] = rejected
            old = before.get(it["name"], {})
            if (bool(old.get("check")), bool(old.get("reject"))) != (liked, rejected):
                changed = True
                if not first or it["name"] in self._cap_for_dev:
                    self._marks_to_snap(it["name"])
        return changed

    def _tg_session(self, run_id: int, host: str, port: int):
        """Do what its page does: list once, then ask for anything newer every
        quarter second; re-list every 5 s (Likes / Rejects set on the iPad, and
        anything missed), check the camera every 3 s."""
        items = self._tg_list(host, port)
        with self._lock:
            if run_id != self._run_id:
                return
            self._tg_apply_list(items, first=True)
            self._tg_last = max(items) if items else 0
            self._tg_relist = False
            self.state = "connected"
            self.transport = "TetherGallery"
            self.message = f"Connected to {host} (TetherGallery)."
            log.info("wireless: connected to TetherGallery, %d shots on the device", len(items))
            self._add_log(f"Connected (TetherGallery) — {len(items)} shots on the device")
            self._emit_state()
            self._emit_marks()
        fails = 0
        t_list = t_cam = time.time()
        while True:
            with self._lock:
                if run_id != self._run_id or not self._want:
                    return
            now = time.time()
            try:
                if now - t_cam >= 3:
                    t_cam = now
                    cam = self._http(host, port, "/cgi-bin/do_commands.py?command=camera", timeout=5)
                    cam = cam.decode("utf-8", "replace").strip()
                    cam = None if cam in ("", "nocamera") else re.sub(r"<[^>]+>", "", cam)[:40]
                    if cam != self._camera:
                        with self._lock:
                            self._camera = cam
                            self._add_log(f"Camera: {cam}" if cam else "No camera on the device")
                            self._emit_state()
                if (now - t_list >= 5 or self._tg_relist or self._tg_list_due) and self._tg_pending == 0:
                    t_list = now
                    self._tg_list_due = False
                    items = self._tg_list(host, port)
                    with self._lock:
                        if self._tg_relist:          # after "clear": numbering starts over
                            self._tg_relist = False
                            self._tg_last = max(items) if items else 0
                        if self._tg_apply_list(items, first=False):
                            self._emit_marks()
                        self._emit_state()
                body = self._http(host, port, f"/cgi-bin/get_images.py?id={self._tg_last}", timeout=10)
                fails = 0
                new = parse_tg_items(body.decode("utf-8", "replace"))
                new = {i: it for i, it in new.items() if i > self._tg_last}
                self._heard()
                if not new:
                    time.sleep(TG_POLL_SEC)
                    continue
                with self._lock:
                    for i in sorted(new):
                        it = new[i]
                        self._path_for[it["name"]] = it["path"]
                        if it["name"] not in self._device_files:
                            self._device_files.append(it["name"])
                        m = self._marks.setdefault(it["name"], {})
                        m["star"] = m["check"] = it["like"] == "like"
                        m["reject"] = it["like"] == "reject"
                        self._queue(it["name"])
                    self._tg_last = max(new)
                    self._emit_state()
            except Exception as e:  # noqa: BLE001
                fails += 1
                if fails >= 4:
                    log.info("wireless: TetherGallery stopped answering (%s)", type(e).__name__)
                    return
                time.sleep(0.8)

    def _tg_command(self, command: str, dev: str):
        host, port = self.prefs.get("host"), self.prefs.get("port", DEFAULT_PORT)
        q = urllib.parse.urlencode({"command": command, "file": dev})
        with self._lock:
            self._tg_pending += 1

        def go():
            try:
                with self._tg_cmd_lock:      # its marks toggle: keep them in the order given
                    self._http(host, port, "/cgi-bin/do_commands.py?" + q, timeout=8)
            except Exception as e:  # noqa: BLE001
                log.warning("wireless: TetherGallery command failed (%s)", type(e).__name__)
                self._add_log("The device didn't take that mark (it will show its own state shortly)")
            finally:
                with self._lock:
                    self._tg_pending -= 1
            self._tg_relist_soon()
        threading.Thread(target=go, name="wireless-tg-cmd", daemon=True).start()

    def _tg_relist_soon(self):
        """Re-read its list on the next round (its own truth for the marks)."""
        self._tg_list_due = True

    def _tg_clear(self):
        """Its Cmd+U (command=clear) then what its Cmd+R reload sends (command=reload)."""
        host, port = self.prefs.get("host"), self.prefs.get("port", DEFAULT_PORT)
        ok = True
        try:
            self._http(host, port, "/cgi-bin/do_commands.py?command=clear", timeout=20)
            time.sleep(0.5)
            self._http(host, port, "/cgi-bin/do_commands.py?command=reload", timeout=20)
            time.sleep(1.0)
        except Exception as e:  # noqa: BLE001
            ok = False
            log.warning("wireless: clearing TetherGallery failed (%s)", type(e).__name__)
        with self._lock:
            self._erasing = False
            self._forget_device_shots()
            self._path_for = {}
            self._tg_relist = True
            if ok:
                self._add_log("The device is clear for a new session (Snap keeps its copies)")
                log.info("wireless: device cleared for a new session")
            else:
                self._add_log("Clearing the device may not have finished — check its page")
                self._emit({"type": "notice", "message": "Clearing the device may not have finished — check its page."})
            self._emit_state()
            self._emit_marks()

    def _heard(self):
        self._last_heard = time.time()

    # ------------------------------------------------------------ device battery
    def _battery_loop(self):
        while True:
            time.sleep(BATTERY_CHECK_SEC if self._battery_probed else 3.0)
            if not (self.mode_on and self.state == "connected"):
                continue
            host, port = self.prefs.get("host"), self.prefs.get("port", DEFAULT_PORT)
            paths = [self._battery_path] if self._battery_path else ([] if self._battery_probed else list(BATTERY_PATHS))
            found = None
            for path in paths:
                try:
                    body = self._http(host, port, path, timeout=4).decode("utf-8", "replace")
                except Exception:
                    continue
                found = parse_battery(body, bare_ok="do_commands" not in path and "status" not in path)
                if found:
                    if self._battery_path != path:
                        self._battery_path = path
                        self._add_log("The device reports its battery")
                        log.info("wireless: device battery found")
                    break
            if not self._battery_probed and not found:
                self._add_log("The device doesn't report its battery")
            self._battery_probed = True
            if found != self._battery:
                with self._lock:
                    self._battery = found
                    self._emit_state()

    def _find_port(self, host: str, port: int) -> int:
        """The port InstaTether's page and Socket.IO answer on. A port typed
        with the address is used as it is; otherwise the last one that worked,
        then the usual ones. Raises DeviceNotFound saying what each port gave."""
        cands = [port] if self.prefs.get("portGiven") else [port] + [p for p in COMMON_PORTS if p != port]
        notes = []
        for p in cands:
            verdict, note = self._probe(host, p)
            if verdict == "ok":
                kind = "TetherGallery" if note == "tethergallery" else "InstaTether"
                if p != port or kind != getattr(self, "_found_kind", None):
                    with self._lock:
                        self.prefs["port"] = p
                        _save_prefs(self.prefs)
                    self._add_log(f"Found {kind} on port {p}")
                    log.info("wireless: %s found on port %s", kind, p)
                self._found_kind = kind
                return p
            notes.append(f"port {p}: {note}")
            if verdict == "nohost":
                break        # the address itself doesn't answer: no use trying other ports
        raise DeviceNotFound(host, notes)

    def _probe(self, host, p):
        """('ok' | 'no' | 'nohost', what it gave)."""
        try:
            body = self._http(host, p, "/", timeout=4).decode("utf-8", "replace")
            final = getattr(self, "_last_final_url", "")
            if _looks_like_tethergallery(body):
                return "ok", "tethergallery"
            eio = self._eio_status(host, p)
            if _looks_like_instatether(body) or eio == "ok":
                return "ok", ""
            return "no", "a different web page (not InstaTether): " + _describe_page(body, host, p, final, eio)
        except urllib.error.HTTPError as e:
            if self._eio_ok(host, p):
                return "ok", ""      # InstaTether, its page broken (repaired after connecting)
            return "no", f"HTTP {e.code} (a web server, but not InstaTether's page)"
        except Exception as e:  # noqa: BLE001
            _why, kind = _explain(e, host, p)
            if kind in ("name not found", "no route / blocked", "no network", "timed out"):
                return "nohost", kind
            return "no", kind

    def _eio_ok(self, host, p) -> bool:
        return self._eio_status(host, p) == "ok"

    def _eio_status(self, host, p) -> str:
        """'ok', or what its Socket.IO address gave instead (for the report)."""
        try:
            b = self._http(host, p, "/socket.io/?EIO=4&transport=polling", timeout=4)
            if b.lstrip()[:2] == b"0{":
                return "ok"
            t = b[:40].decode("utf-8", "replace")
            return "answered " + re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)).strip()[:30]
        except urllib.error.HTTPError as e:
            return f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001
            return type(e).__name__

    def _http(self, host, port, path, timeout=HTTP_TIMEOUT) -> bytes:
        with _open(f"http://{host}:{port}{path}", timeout) as r:
            self._last_final_url = r.geturl()
            return r.read()

    def _fetch_listing(self, host, port):
        """GET / -- exactly what the device's own page does on load: it starts
        the device's tethering and folder watch, and lists the shots."""
        page = self._http(host, port, "/").decode("utf-8", "replace")
        found = _IMG_RE.findall(page) or _ANY_IMG_RE.findall(page)
        files = list(dict.fromkeys(html.unescape(m) for m in found))   # in order, once each
        stars, selects = set(), set()
        for path, dest in (("/static/stars.txt", stars), ("/static/selects.txt", selects)):
            try:
                dest.update(x.strip() for x in self._http(host, port, path).decode("utf-8", "replace").split("\n") if x.strip())
            except Exception:
                pass
        return files, stars, selects

    def _took_listing(self, files, stars, selects):
        if files is None:      # its page couldn't be read: keep what we know
            self._first_listing = False
            return
        self._device_files = list(files)
        for name in files:
            m = self._marks.setdefault(name, {})
            m["star"], m["check"] = name in stars, name in selects
        if getattr(self, "_first_listing", True):
            # first time with this device: what's already there is offered, not pulled
            self._first_listing = False
            earlier = [n for n in files if n.lower().endswith(IMAGE_EXT) and n not in self._seen]
            self._seen.update(files)
            how = self.prefs.get("earlier", "offer")
            if how == "all":
                self._earlier = []
                for n in earlier:
                    self._queue(n)
                if earlier:
                    self._add_log(f"Bringing in the {len(earlier)} shots already on the device (Settings > Wireless)")
            elif how == "none":
                self._earlier = []
            else:
                self._earlier = earlier
        else:
            # back after a drop-out: shots taken meanwhile come in now
            missed = [n for n in files if n not in self._seen]
            if missed:
                self._add_log(f"{len(missed)} shots taken while disconnected — bringing them in")
            for n in missed:
                self._queue(n)

    def _forget_device_shots(self):
        """The device's shots and marks are gone (erased there): Snap keeps its
        copies and their ratings, but they're no longer linked to the device."""
        self._seen, self._name_for, self._device_files, self._earlier = set(), {}, [], []
        self._marks, self._cap_for_dev, self._dev_for_cap, self._dev_for_base = {}, {}, {}, {}

    def _repair_mark_files(self, sio: SocketIO, host, port, force=False) -> bool:
        """Make sure the device's stars.txt and selects.txt exist (its page
        can't load without them). Done with its own check_toggle / star_toggle
        on a name that isn't a shot: that writes both files and leaves the
        marks as they were. One step at a time (it handles each message on its
        own thread)."""
        dummy = "snap-clear-marks.tmp"

        def files_ok():
            try:
                st = self._http(host, port, "/static/stars.txt").decode("utf-8", "replace")
                se = self._http(host, port, "/static/selects.txt").decode("utf-8", "replace")
                return dummy not in st and dummy not in se
            except Exception:
                return False

        if not force and files_ok():
            return True
        for _ in range(3):
            sio.emit("check_toggle", dummy)    # writes both files (dummy starred + selected)
            time.sleep(0.6)
            sio.emit("star_toggle", dummy)     # takes it out of both, writes both again
            time.sleep(0.8)
            if files_ok():
                return True
        return False

    def _erase_device(self, sio: SocketIO):
        """The device page's two Advanced buttons in one go: "Remove Stars"
        (star_erase) then "Erase all images and reset" (full_reset). Its
        star_erase deletes stars.txt / selects.txt and its page can't load
        until they exist again, so they're written back (empty) with its own
        check_toggle / star_toggle on a name that isn't a shot. One step at a
        time: the device handles each message on its own thread."""
        host, port = self.prefs.get("host"), self.prefs.get("port", DEFAULT_PORT)
        ok = False
        try:
            sio.emit("star_erase")
            time.sleep(0.8)
            ok = self._repair_mark_files(sio, host, port, force=True)
            sio.emit("full_reset")                 # deletes its shots, restarts its tethering
            time.sleep(3.5)
            self._http(host, port, "/")            # its page loads again (and its watch runs)
        except Exception as e:  # noqa: BLE001
            log.warning("wireless: clearing the device failed (%s)", type(e).__name__)
            ok = False
        with self._lock:
            self._erasing = False
            self._forget_device_shots()
            if ok:
                self._add_log("The device is clear for a new session (Snap keeps its copies)")
                log.info("wireless: device cleared for a new session")
            else:
                self._add_log("Clearing the device may not have finished — check its page")
                self._emit({"type": "notice", "message": "Clearing the device may not have finished — check its page."})
            self._emit_state()
            self._emit_marks()

    # ------------------------------------------------------------ device events
    def _on_device_event(self, name: str, data):
        self._heard()
        with self._lock:
            if name == "new_image":
                fn = str((data or {}).get("filename") or "")
                if self._settling:
                    self._buffered.append(fn)
                    return
                if fn and fn not in self._device_files:
                    self._device_files.append(fn)
                self._queue(fn)
                self._emit_state()
            elif name == "star_get":
                d = data or {}
                fn = str(d.get("filename") or "")
                if not fn:
                    return
                m = self._marks.setdefault(fn, {})
                changed = (m.get("star"), m.get("check")) != (bool(d.get("starred")), bool(d.get("checked")))
                m["star"], m["check"] = bool(d.get("starred")), bool(d.get("checked"))
                if changed:
                    self._emit_marks()
                    self._marks_to_snap(fn)
            elif name in ("gphoto2_output", "gphoto2_status"):
                text = str((data or {}).get("output") or (data or {}).get("status") or "")
                if "FTP Mode" in text:
                    if self._last_ftp is not True:
                        self._last_ftp = True
                        self._emit_state()
                    return   # it repeats this every second
                if text.startswith("ADDED "):
                    return   # its own echo of new_image
                if "RESET COMPLETE" in text:
                    # its "Erase all images and reset": the device starts its list (and
                    # maybe its names) over. Snap keeps its copies; new shots of an old
                    # name get their own name in Snap.
                    if not self._erasing:
                        self._forget_device_shots()
                        self._add_log("The device was reset (its shots erased there; Snap keeps its copies)")
                        self._emit_state()
                        self._emit_marks()
                    return
                self._add_log(text)
            elif name in ("ftp_connected", "ftp_disconnected"):
                self._last_ftp = True
                self._add_log(str((data or {}).get("ftpconsolemessage") or name))

    def _queue(self, device_name: str):
        if not device_name or not device_name.lower().endswith(IMAGE_EXT):
            return
        if device_name in self._name_for:
            return   # already here
        self._seen.add(device_name)
        self._name_for[device_name] = ""   # reserved; becomes the Snap name once saved
        self._dl_queue.put((self._run_id, device_name, time.time()))

    # ------------------------------------------------------------ downloading
    def _downloader(self):
        while True:
            item = self._dl_queue.get()
            if item is None:
                return
            _run, name, t_detected = item
            host, port = self.prefs.get("host"), self.prefs.get("port", DEFAULT_PORT)
            data = None
            t0 = time.time()
            # the device announces a shot as soon as its file appears: wait for the whole JPEG
            while time.time() - t0 < 30:
                try:
                    path = self._path_for.get(name) or ("images/" + name)
                    data = self._http(host, port, "/" + urllib.parse.quote(path.lstrip("/"), safe="/"), timeout=20)
                    if len(data) > 1000 and data[:2] == b"\xff\xd8" and data.rstrip(b"\x00")[-2:] == b"\xff\xd9":
                        break
                except Exception:
                    pass
                data = None
                with self._lock:
                    if not self._want:
                        break
                time.sleep(0.4)
            with self._lock:
                if data is None:
                    self.failed += 1
                    self._name_for.pop(name, None)
                    self._seen.discard(name)       # tried again on the next reconnect
                    self._add_log("A shot couldn't be fetched from the device (it will be tried again on reconnect)")
                    log.warning("wireless: a shot couldn't be fetched")
                    self._emit_state()
                    continue
                snap_name = self._unique_name(name)
                self._name_for[name] = snap_name
                self._dev_for_base[os.path.splitext(snap_name)[0]] = name
            try:
                self.worker._submit_for_preview(snap_name, data, t_detected, None, None)
            except Exception:
                log.error("wireless: handing a shot to Snap failed:\n%s", traceback.format_exc())
                continue
            with self._lock:
                self.received += 1
                log.info("wireless: shot %d in (%.1f MB, %.2f s after the device announced it)",
                         self.received, len(data) / 1e6, time.time() - t_detected)
                self._emit_state()

    def _unique_name(self, device_name: str) -> str:
        """The camera's file name, as Snap keeps it -- unless Snap already has a
        shot of that name in this session (the device was reset, the counter
        wrapped...): then DSC_1234_2.JPG."""
        base, ext = os.path.splitext(device_name)
        reg = self.worker.registry
        cand, n = base, 1
        while True:
            if reg.find(cand) is None and cand not in self._pending_bases:
                self._pending_bases.add(cand)
                return cand + ext
            n += 1
            cand = f"{base}_{n}"

    # ------------------------------------------------------------ Snap's events (all of them pass here)
    def on_worker_event(self, ev: dict):
        t = ev.get("type")
        if t == "file_received" and not ev.get("isRaw"):
            cap = ev.get("capture") or {}
            base, cid = cap.get("baseName"), cap.get("captureId")
            with self._lock:
                dev = self._dev_for_base.get(base)
                self._pending_bases.discard(base)
                if dev and cid:
                    self._cap_for_dev[dev] = cid
                    self._dev_for_cap[cid] = dev
                    self._ratings[cid] = int(cap.get("rating") or 0)
                    if self._sio:
                        self._sio.emit("star_get", dev)   # its marks (the iPad may have starred it already)
                    self._marks_to_snap(dev)
                    self._emit_marks()
        elif t == "rating_changed":
            cid = ev.get("captureId")
            with self._lock:
                dev = self._dev_for_cap.get(cid)
                if not dev:
                    return
                rating = int(ev.get("rating") or 0)
                self._ratings[cid] = rating
                if not self.prefs.get("sendRatings", True):
                    return
                if getattr(self, "kind", "") == "TetherGallery":
                    if self.state != "connected":
                        return
                    m = self._marks.setdefault(dev, {})
                    want = rating > 0
                    if bool(m.get("check")) != want:      # its Like toggles
                        m["star"] = m["check"] = want
                        if want:
                            m["reject"] = False
                        self._tg_command("like_add", dev)
                        self._emit_marks()
                    return
                if not self._sio:
                    return
                m = self._marks.setdefault(dev, {})
                want = rating > 0
                if bool(m.get("star")) != want:
                    # its page toggles; un-starring there also clears the ✓
                    m["star"] = want
                    if not want:
                        m["check"] = False
                    self._sio.emit("star_toggle", dev)
                    self._sio.emit("star_get", dev)
                    self._emit_marks()

    def _marks_to_snap(self, dev: str):
        """A star / ✓ from the device -> Snap's rating (1 star if it had none;
        none if the device took the star away)."""
        if not self.prefs.get("takeStars", True) or self.worker is None:
            return
        cid = self._cap_for_dev.get(dev)
        if not cid:
            return
        m = self._marks.get(dev, {})
        starred = bool(m.get("star") or m.get("check"))
        rating = self._ratings.get(cid, 0)
        new = None
        if starred and rating == 0:
            new = 1
        elif not starred and rating > 0:
            new = 0
        if new is not None:
            self._ratings[cid] = new
            self.worker.submit_gallery_command({"type": "set_rating", "captureId": cid, "rating": new})
