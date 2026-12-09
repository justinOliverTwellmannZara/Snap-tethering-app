"""
CameraWorker owns all direct interaction with libgphoto2 (via the `gphoto2`
Python bindings) on a single dedicated background thread.

Why a dedicated thread rather than calling gphoto2 straight from asyncio:
libgphoto2 calls are blocking C calls with no async story, and the camera
itself cannot safely handle overlapping/concurrent commands. Running them
all on one thread, pulled one at a time off a queue, gives us exactly the
"controlled asynchronous queue" and "never send conflicting commands
simultaneously" behavior the spec requires, without blocking the asyncio
event loop that serves the browser UI.

Communication out of this thread (status changes, capture events, errors)
is pushed into an asyncio.Queue via loop.call_soon_threadsafe, so the
websocket server can broadcast it to the browser without any locking on
the asyncio side.

CURRENT DEFAULT: EVENTS MODE (config.DETECTION_MODE = "events")

One persistent PTP session is opened at connect and held. The camera pushes a
FILE_ADDED event (exact folder + filename) for every new shot -- physical
shutter or app-fired -- via wait_for_event(); libgphoto2 adds each file to its own
caches, so no folder listing is ever needed and detection cost stays flat no
matter how many files are on the card. Verified on the D810 with event_probe.py:
shutter stays alive through long 200 ms event polling incl. bursts, PROVIDED the
Nikon "controlmode" release below keeps running. Events do NOT survive across
sessions (a shot taken while no session is open is never announced), which is why
this must be ONE persistent session. Files already on the card at connect are
never announced (there is deliberately no baseline listing). Set
CAMERATETHER_DETECTION=polling (or config.DETECTION_MODE = "polling") to fall back
to the older list-and-diff scan described below.

Warning-only integrity check: if free space on the card drops and no new-file event
arrives within INTEGRITY_MISSED_SHOT_SEC, an error is shown ("a shot may have been
missed"). It does NOT auto-recover.

HOW CAPTURE DETECTION WORKED BEFORE (polling mode, still available) -- READ THIS
BEFORE CHANGING THE POLLING CODE:

Two rounds of hardware investigation on the actual Nikon body this app
targets found:

  1. Sustained wait_for_event() polling disables the physical shutter
     release. Confirmed via bare `gphoto2 --wait-event=15s` (no app code
     involved): shutter dead throughout. A plain idle `gphoto2 --shell`
     (session open, but NOT calling wait_for_event) left the shutter
     working. This ruled OUT "any open PTP session at all" as the cause,
     at that point.

  2. BUT: a version of this app that opened ONE continuous PTP session
     (a single camera.init() held for the app's whole runtime) and did
     repeated lightweight, non-event, non-blocking operations inside that
     one session (periodic folder listing, matching what `gphoto2
     --list-files` does) STILL left the shutter dead -- even before any
     scan had necessarily run, just from being connected and idle.

  3. The CLI test that originally looked safe (`while true; do gphoto2
     --list-files; sleep 2; done`) was structurally different from #2 in
     a way that was missed at first: each loop iteration spawns a BRAND
     NEW gphoto2 process, which opens its OWN fresh PTP session and FULLY
     CLOSES it before exiting, before the next iteration opens another.
     It never holds one session open across iterations.

UPDATE: the actual cause was identified. The photographer noticed that
with Capture One, the camera's LCD shows a "PC" mode indicator briefly on
connect, then reverts to the normal shooting display -- at which point
the camera can be operated locally again. Our code never did the
equivalent "revert" step. libgphoto2 exposes exactly this as a Nikon-
specific config property called "controlmode" (wrapping PTP's
ChangeCameraMode vendor operation); setting it to 0 releases the camera
back to local control while the USB connection stays open. See
_release_control_mode() below, called after every connect, scan, and
capture -- THIS is what actually keeps the physical shutter usable, not
session lifetime.

ARCHITECTURE UPDATE 2 (reverted): a persistent-session version was tried
next (self.camera opened once at connect, kept open across every scan/
capture/settings call) specifically to fix a real problem -- a long
session gets progressively slower, since folder_list_files() costs
roughly one PTP round-trip per file already in the folder, and every
fresh gp.Camera() per operation paid that full cost from scratch every
single time. The theory was that reusing one Camera object would let
libgphoto2's internal per-object filesystem cache help across scans.

CONFIRMED ON HARDWARE: this broke capture detection completely. Every
scan reported "0 known, full=True" forever, even after 8 successful
captures, each scan completing in ~0.01s -- far too fast to be a real USB
query. libgphoto2 was caching the FIRST (empty) listing internally and
replaying it from memory on every subsequent call on that same object,
never re-querying the camera at all. A fresh gp.Camera() per operation
has no stale cache to return, which is why session-per-operation
(reverted back to, and now in place below) actually works, just slower
as file count grows. Don't retry the persistent-session idea without
first finding a genuine cache-invalidation API (something equivalent to
gp_filesystem_reset) -- simply reusing the Camera object across calls is
actively wrong, not just unhelpful. The scaling-slowdown problem is still
real and still needs a different fix; this one didn't work.

CAMERA SCREEN REVIEW (v4.2): libgphoto2 puts a Nikon into "PC control" mode
whenever it fires the shutter (trigger_capture), and every "controlmode" write
sends a ChangeCameraMode command. Sending that command the moment a new shot
arrives -- which v4.1 did after every file event, plus every 2 s -- is the most
likely reason the camera's own image review vanished. With the review switch on
(see config.LCD_REVIEW_HOLD_SEC) the release is only sent right after an
APP-fired shot (the only time the camera is actually in PC mode), and the idle
release / RAW copies wait until the camera has had time to show the picture.
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import gphoto2 as gp

import config
import file_manager
import ptp_raw
import focus
import orientation
import raw_preview
import raw_render

log = logging.getLogger("camera_worker")

RAW_EXTENSIONS = {".nef", ".nrw"}

_PAUSED = object()  # a RAW copy stepped aside for a new shot (see _read_file)

# If the camera answers a shutter command with "busy" (e.g. still finishing the
# previous shot), retry every 50 ms for up to this many attempts (~1 s).
TRIGGER_BUSY_RETRIES = 20

# Curated list of config names to expose as camera settings (Phase 11).
# Not every camera/model exposes every one of these -- each is read with
# its own try/except, and anything unsupported is simply left out of the
# settings panel rather than shown as a dead control. Labels are a
# fallback for display; the camera's own widget label (when available)
# is preferred.
SETTINGS_KEYS = [
    (["iso"], "ISO"),
    (["aperture", "f-number"], "Aperture"),
    (["shutterspeed"], "Shutter Speed"),
    (["whitebalance"], "White Balance"),
    (["colortemperature", "whitebalancebias", "kelvin", "d01e"], "Color Temperature (K)"),
    (["imagequality"], "Image Quality"),
    (["meteringmode"], "Metering Mode"),
    (["picturecontrol", "picturestyle"], "Picture Control"),
]


# Settings the engine drives itself (SAVE TO, live view, remote shooting):
# listed in "All camera settings" but never changed from the panel, because
# changing them by hand would break tethering until the app is restarted.
MANAGED_SETTINGS = {
    "capturetarget", "recordingmedia", "controlmode", "viewfinder", "opcode",
    "applicationmode", "imagereview", "autofocusdrive", "changeafarea",
    "liveviewimagezoomratio", "capture", "eosremoterelease", "bulb", "movie",
}

# gphoto2 widget types (python-gphoto2 constants; numbers as a fallback)
_W_WINDOW = getattr(gp, "GP_WIDGET_WINDOW", 0)
_W_SECTION = getattr(gp, "GP_WIDGET_SECTION", 1)
_W_TEXT = getattr(gp, "GP_WIDGET_TEXT", 2)
_W_RANGE = getattr(gp, "GP_WIDGET_RANGE", 3)
_W_TOGGLE = getattr(gp, "GP_WIDGET_TOGGLE", 4)
_W_RADIO = getattr(gp, "GP_WIDGET_RADIO", 5)
_W_MENU = getattr(gp, "GP_WIDGET_MENU", 6)
_W_BUTTON = getattr(gp, "GP_WIDGET_BUTTON", 7)
_W_DATE = getattr(gp, "GP_WIDGET_DATE", 8)


def _json_value(v):
    """Widget values as JSON-friendly scalars."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)


def _raise_library_cache(pictures: int = 8):
    """libgphoto2 keeps only 2 downloaded pictures in its cache by default
    (setting libgphoto/cached-images); camera-memory shots live ONLY there until
    we copy them. Raise it where python-gphoto2 exposes the setting (must run
    before the first camera-memory download; the library reads it once)."""
    fn = getattr(gp, "gp_setting_set", None)
    if fn is None:
        log.info("libgphoto2 cache setting not available -- relying on immediate copies")
        return
    try:
        fn("libgphoto", "cached-images", str(pictures))
        log.info("libgphoto2 cache raised to %d pictures", pictures)
    except Exception as e:
        log.info("libgphoto2 cache setting failed (%s) -- relying on immediate copies", e)


class CameraWorker:
    def __init__(self, loop: asyncio.AbstractEventLoop, out_queue: asyncio.Queue,
                 dest_dir_provider, session=None):
        self._loop = loop
        self._out_queue = out_queue
        self._dest_dir_provider = dest_dir_provider  # callable -> Path
        # Object with .get() / .new_session() (main.DestinationState). Optional so
        # older callers and tests that pass only a provider keep working.
        self._session = session

        self._cmd_queue: "queue.Queue[dict]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._running = False

        # Deliberately NO persistent `self.camera` -- every operation opens
        # its own short-lived session. A persistent-session version was
        # tried and confirmed to actively break capture detection (stale
        # libgphoto2 filesystem cache never re-queries the camera) -- see
        # _attempt_connect's docstring before touching this again.
        self.connected = False
        self.model: str | None = None
        self.last_battery = None

        self.registry = file_manager.CaptureRegistry()
        self.preview_source = config.DEFAULT_PREVIEW_SOURCE
        self.settings_snapshot: list[dict] = []

        # Gallery/thumbnail/rating requests never touch the camera at all,
        # so they run on their own thread pool instead of the camera
        # worker's serialized command queue -- otherwise arrow-key
        # navigation and thumbnails have to wait behind whatever the
        # camera thread is currently doing (a scan, a RAW transfer),
        # which is exactly the sluggishness this was built to avoid.
        self._gallery_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="gallery")
        # New shots: save + preview + thumbnail. Two workers so a slow render never
        # holds up the next shot, but results are handed to the window strictly in
        # shot order (see _emit_in_order) -- 4.6 let them finish in any order,
        # which made the view jump backwards during fast shooting.
        self._preview_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="preview")
        # Focus-point lookups (an exiftool run each) on their own worker, so they
        # never compete with getting the next shot on screen.
        self._focus_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="focus")
        self._order_lock = threading.Lock()
        self._next_seq = 0
        self._emit_seq = 0
        self._ready_events: dict[int, list[dict]] = {}
        # Files the camera announced while a RAW copy was running (see _read_file).
        self._event_backlog: list[tuple[str, str]] = []
        # A RAW copy that stepped aside for a new shot: (folder, name) -> (buffer, bytes read)
        self._raw_partial: dict[tuple[str, str], tuple[bytearray, int]] = {}
        self._partial_read_ok: bool | None = None  # None = not tried yet on this camera
        # --- per-shot timing shown in the window (4.7.1) ---
        self._announced_at: dict[tuple[str, str], float] = {}  # file -> when the camera announced it
        self._trigger_times: list[float] = []   # app shutter clicks, matched to the next shot
        self._busy_sec = 0.0                    # time the camera answered "busy" during a download
        # everything else the camera reports (capture complete, setting changes...),
        # with times, so a shot's "camera" time can be broken down (4.7.4)
        self._event_trace: list[tuple[float, str]] = []
        self._trigger_accepted: dict[float, tuple[float, int]] = {}  # click time -> (accepted at, busy retries)
        self._last_read_method = ""
        # (captureId, max_dimension) -> already-generated JPEG bytes, so
        # re-viewing a shot (e.g. arrowing back to one you just looked
        # at) is instant instead of re-decoding/re-resizing every time.
        self._preview_cache: dict[tuple[str, int], bytes] = {}

        self._known_files: set[tuple[str, str]] = set()
        # Cache of the one folder actually holding files, and how many
        # scans since the last full recursive walk -- see
        # _scan_for_new_files for why.
        self._active_folder: str | None = None
        self._scans_since_full_rescan: int = 0
        # RAW files found but not yet transferred -- see _scan_for_new_files.
        # JPEGs are always downloaded immediately (needed for preview);
        # RAWs are drained at most one per scan tick so a burst of shots
        # doesn't block the command queue (thumbnail requests, etc.)
        # behind a string of slow ~50MB transfers.
        self._pending_raw: list[tuple[str, str]] = []
        # (folder, name) -> the Capture that RAW belongs to. Kept separately so a
        # RAW still on the card after "Start new session" lands in its own
        # session's folder and gets its own rating, not the new session's.
        self._pending_raw_owner: dict[tuple[str, str], file_manager.Capture] = {}
        # JPEGs announced by the camera but not downloaded yet (they wait only
        # while app shots are being fired back to back -- see _app_burst_active).
        self._pending_jpeg: list[tuple[str, str]] = []
        # COPY RAW switch: off = RAWs are left on the card (JPEG previews only)
        # SAVE TO switch (4.8): "card" / "both" / "computer" -- see config.DESTINATION_DEFAULT.
        # copy_raw follows it (card = RAWs stay on the card).
        dest = str(getattr(config, "DESTINATION_DEFAULT", "both")).lower()
        self.destination = dest if dest in ("card", "both", "computer") else "both"
        self.copy_raw = self.destination != "card"
        self._pc_for_sdram = False       # we had to put the camera in PC mode for "computer"
        self._opcode_widget = None       # (camera session, widget) reused for every shot
        # RAW-only shooting: RAWs announced with no JPEG, waiting a moment for one
        self._raw_candidates: dict[tuple[str, str], float] = {}
        self._raw_only_mode = False      # learned: the camera is saving RAW only
        self._raw_primary: set[tuple[str, str]] = set()   # RAWs downloaded to be SHOWN
        # "computer" mode: the library names files capt0000.jpg / capt0001.nef...;
        # each JPEG+RAW pair gets one name of our own (CT_0001.JPG / CT_0001.NEF)
        # --- safety net (4.8.1): a failed download is never dropped ---
        self._retry: dict[tuple[str, str], dict] = {}        # waiting for another try
        self._retry_attempts: dict[tuple[str, str], int] = {}  # tries so far (until it succeeds)
        self._whole_only: set[tuple[str, str]] = set()        # re-read these in one go
        self._given_up: dict[tuple[str, str], dict] = {}      # still on the card after many tries
        self._last_fetch_error = ""
        self._journal_loaded = False
        # --- camera memory (SAVE TO COMPUTER), 4.8.2: its own strict-order pipeline ---
        self._mem_queue: list[tuple[str, str]] = []   # announced, not yet collected (oldest first)
        self._mem_shot: dict | None = None            # shot being assembled: {"base", "kinds", "capture"}
        self._mem_hold: dict | None = None            # a RAW waiting to learn if its JPEG follows
        self._mem_raw_only = False                    # learned: camera memory gets RAW only
        self._mem_failing_since: float | None = None
        self._mem_draining = False
        # 4.8.3: each camera-memory file is copied out of libgphoto2's small cache
        # the moment it is announced (see _grab_mem); the bytes wait here in order.
        self._mem_data: dict[tuple[str, str], bytes] = {}
        self._mem_lost = 0        # announced but gone before it could be copied
        # --- live view (4.9): see the "live view" section ---
        self._lv_on = False             # the photographer wants live view
        self._lv_running = False        # the camera is sending frames
        self._lv_cond = threading.Condition()
        self._lv_frame: bytes | None = None
        self._lv_seq = 0
        self._lv_next_at = 0.0
        self._lv_fail_since: float | None = None
        self._lv_last_error = ""
        self._lv_recheck = False        # make sure shots still go where SAVE TO says
        self._lv_reapplied: list[float] = []
        self._lv_media_conflict = False
        self._lv_media_warned = False
        self._lv_stats_at = 0.0
        self._lv_frames_since = 0
        # 4.9.1: frames with their header (focus point), see ptp_raw.py
        self._lv_raw = None              # ptp_raw.RawSession once verified on this connection
        self._lv_raw_state = "untested"  # untested / on / off
        self._lv_focus: dict | None = None
        # 4.9.4: COPY RATED RAWS -- RAWs being copied because they're rated
        self._rated_copy: set[tuple[str, str]] = set()
        self._rated_copy_done = 0
        self._mem_stranded = 0    # a download inside wait_for_event failed (image kept in camera)
        _raise_library_cache()
        self._sdram_names: dict[tuple[str, str], str] = {}
        self._sdram_open: list[dict] = []
        self._sdram_counter = 0
        self._skipped_raw: dict[str, float] = {}   # base name -> when its RAW was skipped
        self._raw_only_warned = False
        self._pending_jpeg_owner: dict[tuple[str, str], file_manager.Capture] = {}
        self._last_app_trigger_at = 0.0
        # Cache of free space (KB) as of the last scan -- lets most scans
        # skip the expensive per-file listing entirely when nothing has
        # changed. See _scan_for_new_files.
        self._last_free_kbytes: int | None = None

        # --- speed: shutter clicks jump the queue; RAW downloads are deferred ---
        # App "capture" clicks never wait in _cmd_queue behind a scan. submit()
        # records the click time here and the worker fires it at the very next
        # checkpoint (see _fire_pending_captures / _checkpoint).
        self._capture_lock = threading.Lock()
        self._pending_capture_times: list[float] = []
        # Last time a new file appeared on the card or a shot was fired. RAW
        # copies wait until this is config.RAW_DEFER_IDLE_SEC old, so big
        # transfers never sit between you and the shutter.
        self._last_shot_activity = 0.0

        # --- detection mode + events-mode state ---
        mode = str(getattr(config, "DETECTION_MODE", "events")).lower()
        self._mode = mode if mode in ("events", "polling") else "events"
        self._cam: gp.Camera | None = None  # the ONE persistent session (events mode only)
        self._last_release_at = 0.0
        self._last_file_event_at = 0.0
        self._last_integrity_at = 0.0
        self._last_health_at = 0.0
        self._free_baseline: int | None = None
        self._free_drop_at: float | None = None
        self._recent_files: dict[tuple[str, str], float] = {}

        # --- camera screen review (see module docstring) ---
        # How the app treats Nikon's control mode (see _release_control_mode):
        #   "camera" = release to camera mode (0) at connect, after shots and every
        #              2 s -- the long-standing behaviour; camera shutter works.
        #   "leave"  = never send a mode command; the camera stays however opening
        #              the connection left it (what Capture One appears to do).
        #   "pc"     = hold remote-control mode (1): camera shutter LOCKED (v4.3).
        #   "c1"     = what Capture One does (seen in a USB recording of it with
        #              the D810): set Nikon "Application Mode" to 1 at connect and
        #              NEVER send the control-mode command; app shots are fired
        #              with InitiateCaptureRecInMedia directly (see _trigger_direct)
        #              instead of libgphoto2's trigger_capture(), which always
        #              switches the camera to remote-control mode first.
        # v4.5: Capture One style is the only behaviour (the other modes were
        # experiments while finding it; their code paths are kept but unused).
        self.control_policy = "c1"
        self._direct_trigger_variant = 0
        self._direct_trigger_unavailable = False
        # "quiet" behaviour (no periodic releases, RAW copies wait) for leave/pc
        self.lcd_review = self.control_policy != "camera"
        self.lcd_review_supported: bool | None = None  # unknown until connected
        # True after an app-fired shot: libgphoto2 then has the camera in PC mode
        # and the control-mode release really is needed.
        self._pc_mode_suspected = False
        self._pc_held = False  # we put the camera in PC mode and it's still there

        # --- camera screen test / quiet listening (see _events_step) ---
        self.listen_interval = 0.0  # always listen continuously (v4.5)
        self._screen_test: dict | None = None  # {"mode", "until"}

        # --- focus checker: capture_id -> Future of focus.focus_for_file() ---
        self._focus_lock = threading.Lock()
        self._focus_futures: dict[str, concurrent.futures.Future] = {}

    # ---------------------------------------------------------------- public API (thread-safe)

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._run, name="CameraWorker", daemon=True)
        self._thread.start()

    def stop(self):
        """Idempotent: the QUIT button and the normal shutdown path both call it."""
        if getattr(self, "_stopped", False):
            return
        self._stopped = True
        self._running = False
        if self._pending_raw:
            log.info("Quitting with %d RAW file(s) still queued -- copying them before exiting so nothing on the card (and no rating you set) is lost. This can take a while for a lot of shots.",
                      len(self._pending_raw))
        self._cmd_queue.put({"type": "_shutdown"})
        if self._thread:
            # Long enough for the worker thread to finish copying any RAWs still
            # queued on the card (see _drain_pending_raws_on_shutdown) -- quitting
            # must never silently strand photos or lose a rating you just set.
            self._thread.join(timeout=max(10, getattr(config, "SHUTDOWN_RAW_DRAIN_MAX_SEC", 60.0) + 10))
        if self._thread and self._thread.is_alive():
            # Never close the camera from here while the worker thread may still
            # be using it -- two threads in libgphoto2 at once is a crash.
            log.warning("camera thread still busy at exit -- leaving the USB session to macOS")
        else:
            self._safe_exit(self._cam)
            self._cam = None
            log.info("camera connection closed")
        self._preview_executor.shutdown(wait=True)  # last shots saved + shown before exit
        self._gallery_executor.shutdown(wait=False)
        self._focus_executor.shutdown(wait=False)

    def submit(self, command: dict):
        if command.get("type") == "capture":
            # Shutter clicks skip the command queue entirely: record the click
            # and just poke the worker awake. It fires them at its next
            # checkpoint, even in the middle of a scan.
            with self._capture_lock:
                self._pending_capture_times.append(time.time())
            self._cmd_queue.put({"type": "_wake"})
            return
        self._cmd_queue.put(command)

    # ---------------------------------------------------------------- emitting events to asyncio

    def _emit(self, event: dict):
        event.setdefault("ts", time.time())
        try:
            self._loop.call_soon_threadsafe(self._out_queue.put_nowait, event)
        except RuntimeError:
            pass  # event loop already closed (shutting down) -- nobody to tell

    @staticmethod
    def _safe_exit(cam: gp.Camera | None):
        if cam is None:
            return
        try:
            cam.exit()
        except gp.GPhoto2Error:
            pass

    def _mark_disconnected(self, emit_status: bool = True):
        """Single place to record a disconnect. Critically, this clears
        the cached _active_folder/_scans_since_full_rescan state from the
        folder-listing speedup (_scan_for_new_files) -- without this, a
        stale folder path from before the disconnect caused a repeating
        "Directory not found" error loop after reconnecting, since the
        cached path isn't guaranteed valid on a fresh session. Every
        disconnect site should call this instead of setting
        self.connected = False directly.
        """
        self.connected = False
        self._pc_held = False
        self._lv_raw = None
        self._lv_raw_state = "untested"
        self._lv_raw_announced = False
        self._lv_focus = None
        if self._lv_on or self._lv_running:
            self._lv_on = self._lv_running = False
            with self._lv_cond:
                self._lv_cond.notify_all()
            self._emit({"type": "liveview", "state": "off", "reason": "camera disconnected"})
        self._raw_partial = {}   # half-copied RAW: start that file over after reconnect
        if self._mem_queue and self._mem_data:
            try:
                self._drain_memory(None, final=True)  # already copied: save them, no camera needed
            except Exception:
                log.error("saving camera-memory files at disconnect failed:\n%s", traceback.format_exc())
        self._mem_data = {}
        if self._mem_hold is not None:
            self._mem_release_hold(raw_only=True)  # already downloaded: save it
        lost = [k for k in list(self._retry) + self._pending_jpeg + self._pending_raw + list(self._raw_candidates)
                + self._mem_queue if k[0] == "/"]
        self._mem_queue = []
        self._mem_shot = None
        if lost:
            names = sorted({self._display_name(*k) for k in lost})
            log.error("safety net: camera disconnected with %d file(s) still in its memory (SAVE TO COMPUTER): %s",
                      len(names), names)
            self._emit({"type": "error", "message": f"The camera disconnected before {len(names)} file(s) in its "
                        f"memory were copied: {', '.join(names[:6])}. SAVE TO COMPUTER keeps no copy on the card."})
            for k in lost:
                self._retry.pop(k, None)
                self._raw_candidates.pop(k, None)
            self._pending_jpeg = [k for k in self._pending_jpeg if k[0] != "/"]
            self._pending_raw = [k for k in self._pending_raw if k[0] != "/"]
            self._emit_transfer_status()
        self._active_folder = None
        self._scans_since_full_rescan = 0
        if self._mode != "events":
            # In events mode queued RAWs stay queued: they're still on the card and
            # get copied after reconnect. (Polling mode re-baselines, so it must clear.)
            self._pending_raw = []
            self._pending_raw_owner = {}
            self._pending_jpeg = []
            self._pending_jpeg_owner = {}
            self._event_backlog = []
            self._emit_raw_queue()
        self._last_free_kbytes = None
        if emit_status:
            self._emit({"type": "camera_status", "status": "DISCONNECTED"})

    # ---------------------------------------------------------------- main thread loop

    def _drain_pending_raws_on_shutdown(self):
        """Called once, right after the main loop exits. A rating you set on a shot
        is only written to its .xmp sidecar once that shot's RAW has actually been
        copied (see _save_and_register) -- so a RAW left stranded on the card by a
        quick quit is also a rating silently never written. This finishes any RAW
        copies still queued (deferred by RAW_DEFER_IDLE_SEC) before the app actually
        exits, using whichever session is available, bounded by
        config.SHUTDOWN_RAW_DRAIN_MAX_SEC."""
        if (self._mem_queue or self._mem_hold is not None) and self._cam is not None and self._mode == "events":
            try:
                deadline = time.time() + float(getattr(config, "SHUTDOWN_RAW_DRAIN_MAX_SEC", 60.0))
                while self._mem_queue and time.time() < deadline and self._cam is not None:
                    self._drain_memory(self._cam, final=True)
                self._mem_release_hold(raw_only=True)
                self._preview_executor.submit(lambda: None).result(timeout=30)
            except Exception:
                log.error("shutdown: collecting the camera's memory failed:\n%s", traceback.format_exc())
        if self._raw_candidates and self._cam is not None and self._mode == "events":
            try:
                self._promote_raw_candidates(self._cam, force=True)
            except Exception:
                log.error("shutdown: RAW-only download failed:\n%s", traceback.format_exc())
        if self._pending_jpeg and self._cam is not None and self._mode == "events":
            try:
                self._download_pending_jpegs(self._cam, force=True)
            except Exception:
                log.error("shutdown: JPEG download failed:\n%s", traceback.format_exc())
        if not self._pending_raw and not self._retry:
            self._save_journal()
            return
        deadline = time.time() + float(getattr(config, "SHUTDOWN_RAW_DRAIN_MAX_SEC", 60.0))
        cam = self._cam if self._mode == "events" else None
        opened_here = False
        if cam is None:
            try:
                cam = gp.Camera()
                cam.init()
                opened_here = True
            except gp.GPhoto2Error as e:
                log.warning("Could not reach the camera to copy the %d remaining RAW file(s) (%s) "
                            "-- they stay on the card for next launch.", len(self._pending_raw), e)
                return
        try:
            # queued RAWs, and any download still waiting for a retry
            while (self._pending_raw or self._retry or self._pending_jpeg) and time.time() < deadline:
                if self._pending_raw:
                    self._drain_one_raw(cam, pausable=False)
                elif self._pending_jpeg:
                    self._download_pending_jpegs(cam, force=True)
                elif not self._process_retries(cam):
                    time.sleep(0.1)
            left = [(k, {"kind": "raw", "owner": self._pending_raw_owner.get(k)}) for k in self._pending_raw]
            left += [(k, {"kind": "jpeg", "owner": self._pending_jpeg_owner.get(k)}) for k in self._pending_jpeg]
            self._save_journal(extra=left)
            if left or self._retry or self._given_up:
                names = [self._display_name(*k) for k, _ in left] + [self._display_name(*k) for k in self._retry]
                log.warning("Quitting with %d file(s) not copied -- still on the card, listed for recovery at the "
                            "next connection: %s", len(names) + len(self._given_up), names)
            else:
                log.info("All queued RAW files copied before exiting.")
        finally:
            if opened_here:
                self._safe_exit(cam)

    def _run(self):
        events_mode = self._mode == "events"
        log.info("Detection mode: %s", self._mode)
        while self._running:
            if not self.connected:
                self._discard_pending_captures("Camera disconnected.")
                if events_mode:
                    self._attempt_connect_events()
                else:
                    self._attempt_connect()
                if not self.connected:
                    self._wait_for_command_or_timeout(config.DETECT_POLL_INTERVAL_SEC)
                    continue

            if self._screen_test is not None and self._has_pending_captures():
                self._discard_pending_captures(
                    "Shooting from the app is paused during the camera screen test — use the camera's shutter.")
            # Shutter clicks always go first.
            if self._has_pending_captures():
                self._do_capture()
                continue

            if events_mode:
                self._events_step()
                continue

            try:
                cmd = self._cmd_queue.get(timeout=config.SCAN_POLL_INTERVAL_SEC)
            except queue.Empty:
                self._scan_for_new_files()
                continue

            if cmd["type"] == "_shutdown":
                break
            self._handle_command(cmd)

        self._lv_shutdown()
        try:
            self._queue_rated_raws("quitting")
        except Exception:
            log.error("quit: queuing rated RAWs failed:\n%s", traceback.format_exc())
        self._drain_pending_raws_on_shutdown()

    def _wait_for_command_or_timeout(self, timeout_sec: float):
        try:
            cmd = self._cmd_queue.get(timeout=timeout_sec)
        except queue.Empty:
            return
        if cmd["type"] == "_shutdown":
            self._running = False
        else:
            self._handle_command(cmd)

    # ---------------------------------------------------------------- connection lifecycle

    def _release_control_mode(self, cam: gp.Camera, quiet: bool = False):
        """Put the camera in the control mode the app wants.

        PC-mode switch ON ("Review on camera screen"): hold the camera in PC
        mode (controlmode 1, "PC" on the top LCD) -- what Capture One does. On
        the D810 that is the state in which the Play button / image review work
        while connected; out of PC mode the connected camera locks Play. Only
        sent when the camera isn't already held there.

        Switch OFF: the v4.1 behaviour below (release to 0)."""
        if self.control_policy == "c1":
            if self._pc_mode_suspected:
                # Only if something did put it in remote mode (e.g. the fallback
                # trigger): hand it back, then restore Application Mode 1.
                self._pc_mode_suspected = False
                if self._write_control_mode(cam, 0, quiet):
                    self._set_application_mode(cam, True)
            return
        if self.control_policy == "leave":
            # Never send a mode command. (An app-fired shot still makes
            # libgphoto2 switch the camera to remote-control mode.)
            self._pc_mode_suspected = False
            return
        if self.control_policy == "pc":
            if self._pc_held:
                # already in PC mode (an app-fired shot keeps it there too)
                self._pc_mode_suspected = False
                return
            self._ensure_recording_to_card(cam)
            if self._write_control_mode(cam, 1, quiet):
                self._pc_held = True
                self._pc_mode_suspected = False
            return
        self._pc_held = False
        if self._write_control_mode(cam, 0, quiet):
            self._pc_mode_suspected = False

    def _write_control_mode(self, cam: gp.Camera, value: int, quiet: bool = False) -> bool:
        """Set Nikon's PTP 'controlmode' config (0 = camera mode, 1 = PC mode).
        Original notes (from when this always released to 0):
        set it to 0 (non-PC-control)
        so the camera's physical controls, including the shutter release,
        stay available even while this app remains connected.

        Prefers get_single_config/set_single_config (touches ONLY this one
        widget) over get_config/set_config (reads/writes the camera's
        ENTIRE configuration tree). The full-tree version is confirmed
        working for unlocking the shutter, but is also confirmed very
        slow on this body -- since this now runs on every short-lived
        session (connect, every ~2s scan tick, every capture), that
        added up to serious, compounding lag ("takes forever"/feels like
        a hang). single_config touches one property instead of the whole
        tree and should be dramatically faster. Falls back to the
        full-tree approach if single_config isn't supported by this
        binding/backend, so behavior is preserved either way -- just
        potentially slower on that fallback path.
        """
        t0 = time.time()
        widget = None
        used_single_config = False
        try:
            widget = cam.get_single_config("controlmode")
            used_single_config = True
        except (gp.GPhoto2Error, AttributeError) as e:
            log.info("controlmode: get_single_config unavailable (%s) -- falling back to SLOW full-tree get_config", e)

        if widget is None:
            try:
                cfg = cam.get_config()
                widget = cfg.get_child_by_name("controlmode")
            except gp.GPhoto2Error as e:
                log.info("controlmode: not available at all (%s) -- skipping", e)
                return False

        set_ok = False
        for candidate in (str(value), value):
            try:
                widget.set_value(candidate)
                set_ok = True
                break
            except TypeError:
                continue
        if not set_ok:
            log.warning("controlmode.set_value failed for both str and int forms")
            return False

        ok = False
        try:
            if used_single_config:
                cam.set_single_config("controlmode", widget)
            else:
                cam.set_config(cfg)
            ok = True
        except (gp.GPhoto2Error, AttributeError) as e:
            log.info("controlmode: write of %d failed (%s)", value, e)
        took = time.time() - t0
        if value == 1 or self.lcd_review:
            quiet = False  # rare -- always log PC-mode changes
        if not quiet or took > 0.5:
            log.info("controlmode=%d (%s) took %.2fs (single_config=%s)", value,
                     "PC mode" if value else "camera mode", took, used_single_config)
        return ok

    def _set_application_mode(self, cam: gp.Camera, on: bool):
        """Nikon "Application Mode" (property D1F0): 1 is what Capture One sets.
        On the D810 it's the state that shows "PC" in the frame counter and keeps
        the camera's own shutter and Play button working while connected."""
        want_index = 1 if on else 0
        try:
            widget = cam.get_single_config("applicationmode")
        except (gp.GPhoto2Error, AttributeError) as e:
            log.info("applicationmode: not available on this camera/library (%s)", e)
            return False
        try:
            choices = [widget.get_choice(i) for i in range(widget.count_choices())]
            current = widget.get_value()
            want = next((c for c in choices if c.strip().endswith(str(want_index))), None)
            if want is None:
                want = choices[want_index] if len(choices) > want_index else str(want_index)
            if current == want:
                log.info("applicationmode: already %s", want)
                return True
            widget.set_value(want)
            cam.set_single_config("applicationmode", widget)
            log.info("applicationmode: %s -> %s", current, want)
            return True
        except (gp.GPhoto2Error, TypeError, ValueError) as e:
            log.warning("applicationmode: could not set (%s)", e)
            return False

    _DIRECT_TRIGGERS = ("0x9207,0xffffffff,0x0",  # Nikon InitiateCaptureRecInMedia -> card
                        "0x9207,0xffffffff",      # 1-argument form (some bodies)
                        "0x100e,0x0,0x0")         # standard InitiateCapture

    def _trigger_direct(self, cam: gp.Camera):
        """Fire the shutter the way Capture One does: one capture command, no
        mode switch. Uses libgphoto2's generic "opcode" config to send it.
        Returns None on success, or the last error."""
        err = None
        deadline = time.time() + float(getattr(config, "DIRECT_TRIGGER_BUSY_SEC", 5.0))
        busy_tries = 0
        computer = self.destination == "computer"
        while time.time() < deadline:
            # computer: InitiateCaptureRecInMedia into the camera's memory (SDRAM) instead of the card
            variant = "0x9207,0xffffffff,0x1" if computer else self._DIRECT_TRIGGERS[self._direct_trigger_variant]
            cached = self._opcode_widget
            if cached is not None and cached[0] is cam:
                widget = cached[1]  # (4.8) no settings round-trip before each shot
            else:
                try:
                    widget = cam.get_single_config("opcode")
                except (gp.GPhoto2Error, AttributeError) as e:
                    self._direct_trigger_unavailable = True
                    log.warning("direct trigger: 'opcode' not available in this libgphoto2 (%s)", e)
                    return e
                self._opcode_widget = (cam, widget)
            try:
                widget.set_value(variant)
                cam.set_single_config("opcode", widget)
                if busy_tries:
                    log.info("direct trigger: %s OK after %d busy retr%s", variant, busy_tries,
                             "y" if busy_tries == 1 else "ies")
                else:
                    log.info("direct trigger: %s OK", variant)
                self._last_trigger_busy = busy_tries
                return None
            except gp.GPhoto2Error as e:
                err = e
                code = getattr(e, "code", None)
                if code in (getattr(gp, "GP_ERROR_NOT_SUPPORTED", -6), getattr(gp, "GP_ERROR_BAD_PARAMETERS", -2)) \
                        and not computer and self._direct_trigger_variant < len(self._DIRECT_TRIGGERS) - 1 \
                        and not getattr(self, "_trigger_variant_chosen", False):
                    log.info("direct trigger: %s not accepted (%s) -- trying the next form", variant, e)
                    self._direct_trigger_variant += 1
                    continue
                if code not in (getattr(gp, "GP_ERROR_CAMERA_BUSY", -110),) and "busy" not in str(e).lower():
                    self._opcode_widget = None  # fetch it fresh next time
                busy_tries += 1
                time.sleep(0.03)  # busy / not ready yet (previous shot still finishing)
        return err

    def _set_destination(self, mode: str):
        """SAVE TO switch: card / both / computer."""
        old = self.destination
        self.destination = mode
        self.copy_raw = mode != "card"
        log.info("SAVE TO: %s (was %s)", mode.upper(), old.upper())
        if not self.copy_raw and self._pending_raw:
            # RAWs still waiting on the CARD stay there. RAWs sent to the computer
            # (camera memory, folder "/") only exist there: always finish those.
            keep = [k for k in self._pending_raw if k[0] == "/" or k in self._rated_copy]
            dropped = [k for k in self._pending_raw if k[0] != "/" and k not in self._rated_copy]
            for k in dropped:
                owner = self._pending_raw_owner.pop(k, None)
                if owner is not None:
                    owner.raw_pending = False
                self._raw_partial.pop(k, None)
            self._pending_raw = keep
            if dropped:
                log.info("SAVE TO CARD: %d queued RAW file(s) left on the card", len(dropped))
                self._emit({"type": "gallery",
                            "captures": [c.to_dict() for c in self.registry.all_captures_newest_first()]})
        if self.copy_raw:
            self._skipped_raw.clear()
        ok, detail = True, ""
        if self.connected and self._cam is not None and self._mode == "events":
            ok, detail = self._apply_destination(self._cam)
        self._emit_raw_queue()
        self._emit({"type": "copy_raw", "enabled": self.copy_raw})
        self._emit_destination(ok, detail)

    def _emit_destination(self, ok: bool = True, detail: str = ""):
        self._emit({"type": "destination", "mode": self.destination, "ok": ok, "detail": detail})
        if not ok and detail:
            self._emit({"type": "error", "message": detail})

    def _set_choice(self, cam: gp.Camera, name: str, keywords) -> bool | None:
        """Set a menu-type camera setting to the first choice containing one of
        the keywords. True = set (or already so), False = refused, None = this
        camera has no such setting."""
        try:
            widget = cam.get_single_config(name)
        except (gp.GPhoto2Error, AttributeError):
            return None
        try:
            choices = [widget.get_choice(i) for i in range(widget.count_choices())]
            want = next((c for c in choices if any(k in c.lower() for k in keywords)), None)
            if want is None:
                log.info("%s: no choice like %s among %s", name, keywords, choices)
                return False
            current = widget.get_value()
            if current == want:
                return True
            widget.set_value(want)
            cam.set_single_config(name, widget)
            log.info("%s: %s -> %s", name, current, want)
            return True
        except (gp.GPhoto2Error, TypeError, ValueError) as e:
            log.info("%s: could not set (%s)", name, e)
            return False

    def _apply_destination(self, cam: gp.Camera):
        """Tell the camera where shots go. "computer": its memory (SDRAM), sent
        straight to the computer -- no card needed. Some bodies only accept that
        in remote-control (PC) mode; if so it's switched on (the camera's own
        shutter may then be locked -- the message says so)."""
        computer = self.destination == "computer"
        ok = self._set_choice(cam, "recordingmedia", ("sdram",) if computer else ("card",))
        detail = ""
        if computer and ok is not True:
            log.info("computer mode: recording to the camera's memory refused -- trying with PC mode")
            if self._write_control_mode(cam, 1):
                self._pc_for_sdram = True
                ok = self._set_choice(cam, "recordingmedia", ("sdram",))
                if ok is True:
                    detail = ("SAVE TO COMPUTER: the camera needed remote-control (PC) mode for this; "
                              "its own shutter button may not work while it is on.")
        if not computer and self._pc_for_sdram:
            self._pc_for_sdram = False
            if self._write_control_mode(cam, 0):
                self._set_application_mode(cam, True)
        self._set_choice(cam, "capturetarget", ("internal", "sdram", "ram") if computer else ("card",))
        if computer and ok is not True:
            return False, ("SAVE TO COMPUTER: the camera didn't accept recording to the computer. "
                           "Shots still go to its card.")
        if not computer and ok is False:
            return False, "SAVE TO: the camera didn't switch back to recording on its card."
        if detail:
            return True, detail
        return True, ""

    def _ensure_recording_to_card(self, cam: gp.Camera):
        """In PC mode a Nikon may save shots to its memory buffer (SDRAM) only;
        keep them going to the card with the camera's own file names."""
        if self.destination == "computer":
            return  # _apply_destination sets the camera's memory instead
        try:
            widget = cam.get_single_config("recordingmedia")
            current = widget.get_value()
            if str(current).lower() == "card":
                return
            widget.set_value("Card")
            cam.set_single_config("recordingmedia", widget)
            log.info("recordingmedia: %s -> Card", current)
        except (gp.GPhoto2Error, AttributeError, TypeError, ValueError) as e:
            log.info("recordingmedia: not changed (%s)", e)

    def _apply_image_review(self, cam: gp.Camera):
        """Apply the "Review on camera screen" switch: hold PC mode (or leave
        it), keep shots recording to the card, and set the camera's Image Review
        property where the camera has one (the D810 doesn't)."""
        if self.control_policy == "c1":
            self._ensure_recording_to_card(cam)
            self._set_application_mode(cam, True)
            return
        if self.control_policy == "pc":
            self._ensure_recording_to_card(cam)
            self._release_control_mode(cam)       # -> holds PC mode
        elif self.control_policy == "leave":
            pass                                  # send nothing at all
        elif self._pc_held:
            self._pc_held = False
            self._write_control_mode(cam, 0)      # hand the camera back
        if self.control_policy == "leave":
            return  # don't touch any camera setting in this mode
        want = "On" if self.lcd_review else "Off"
        try:
            try:
                widget = cam.get_single_config("imagereview")
                single = True
            except (gp.GPhoto2Error, AttributeError):
                cfg = cam.get_config()
                widget = cfg.get_child_by_name("imagereview")
                single = False
        except gp.GPhoto2Error as e:
            if self.lcd_review_supported is not False:
                log.info("imagereview: not available on this camera (%s)", e)
            self.lcd_review_supported = False
            return
        self.lcd_review_supported = True
        try:
            current = widget.get_value()
            if current == want:
                log.info("imagereview: already %s", want)
                return
            widget.set_value(want)
            if single:
                cam.set_single_config("imagereview", widget)
            else:
                cam.set_config(cfg)
            log.info("imagereview: %s -> %s", current, want)
        except (gp.GPhoto2Error, TypeError, ValueError) as e:
            log.info("imagereview: could not set to %s (%s)", want, e)

    def _review_hold_active(self) -> bool:
        """True while the camera should be left alone to show the last shot."""
        if not self.lcd_review:
            return False
        hold = float(getattr(config, "LCD_REVIEW_HOLD_SEC", 8.0))
        return (time.time() - self._last_shot_activity) < hold

    def _ensure_capture_target_card(self, cam: gp.Camera):
        """Make sure host-triggered captures (camera.capture()) land on
        the memory card with the camera's normal native filename
        sequence, rather than internal RAM under generic names like
        "capt0000.jpg". Confirmed as the actual cause of the wrong-
        filename problem: comparing a physical-shutter capture's real
        on-card filename against an app-triggered one in the same
        session showed the app-triggered one was ACTUALLY named
        capt0000.jpg on the camera itself (not just a synthetic label
        gphoto2 invented) -- meaning it was captured to RAM, not card.

        Reads the "capturetarget" config and picks whichever available
        choice's label contains "card", rather than hardcoding a value
        that might not match this binding's exact encoding.
        """
        if self.destination == "computer":
            return  # _apply_destination sets the camera's memory instead
        try:
            widget = cam.get_single_config("capturetarget")
        except (gp.GPhoto2Error, AttributeError):
            try:
                widget = cam.get_config().get_child_by_name("capturetarget")
            except gp.GPhoto2Error as e:
                log.info("capturetarget: not available (%s)", e)
                return

        try:
            current = widget.get_value()
            card_choice = None
            for i in range(widget.count_choices()):
                choice = widget.get_choice(i)
                if "card" in choice.lower():
                    card_choice = choice
                    break
            if card_choice is None:
                log.info("capturetarget: no 'card' choice found (current=%s) -- leaving as-is", current)
                return
            if current == card_choice:
                log.info("capturetarget: already %s", card_choice)
                return
            widget.set_value(card_choice)
            try:
                cam.set_single_config("capturetarget", widget)
            except (gp.GPhoto2Error, AttributeError):
                cfg = cam.get_config()
                cfg.get_child_by_name("capturetarget").set_value(card_choice)
                cam.set_config(cfg)
            log.info("capturetarget: changed %s -> %s", current, card_choice)
        except gp.GPhoto2Error as e:
            log.info("capturetarget: read/set failed (%s)", e)

    def _read_one_setting(self, cam: gp.Camera, candidate_names: list[str], fallback_label: str) -> dict | None:
        """Read one config widget's current value and available choices
        (if it's a choice-based widget). Tries each name in
        candidate_names in turn, since the underlying config name varies
        by driver/camera (e.g. aperture is exposed as "f-number" rather
        than "aperture" on this body) -- returns using whichever name
        actually resolved, so a later set_camera_setting call targets the
        right property automatically. Returns None if none of the
        candidate names are exposed at all -- callers should skip it
        rather than show a dead control, per spec ("expose only controls
        actually supported by that camera")."""
        widget = None
        resolved_name = None
        for name in candidate_names:
            try:
                widget = cam.get_single_config(name)
                resolved_name = name
                break
            except (gp.GPhoto2Error, AttributeError):
                pass
            try:
                widget = cam.get_config().get_child_by_name(name)
                resolved_name = name
                break
            except gp.GPhoto2Error:
                continue
        if widget is None:
            return None

        try:
            label = widget.get_label() or fallback_label
        except gp.GPhoto2Error:
            label = fallback_label

        try:
            readonly = bool(widget.get_readonly())
        except gp.GPhoto2Error:
            readonly = False

        try:
            current = widget.get_value()
        except gp.GPhoto2Error:
            current = None

        choices = []
        try:
            count = widget.count_choices()
            choices = [widget.get_choice(i) for i in range(count)]
        except gp.GPhoto2Error:
            pass  # not a choice-based widget (e.g. free text/range) -- that's fine

        range_info = None
        if not choices:
            try:
                lo, hi, step = widget.get_range()
                range_info = {"min": lo, "max": hi, "step": step}
            except gp.GPhoto2Error:
                pass  # not a numeric range widget either -- plain text field is fine

        return {
            "name": resolved_name,
            "label": label,
            "current": current,
            "choices": choices,
            "range": range_info,
            "readonly": readonly,
        }

    def _read_settings_snapshot(self, cam: gp.Camera) -> list[dict]:
        snapshot = []
        for candidates, fallback_label in SETTINGS_KEYS:
            info = self._read_one_setting(cam, candidates, fallback_label)
            if info is not None:
                snapshot.append(info)
        log.info("settings: read %d of %d known settings (camera supports: %s)",
                  len(snapshot), len(SETTINGS_KEYS), [s["name"] for s in snapshot])
        return snapshot

    def _read_all_settings(self, cam: gp.Camera) -> list[dict]:
        """Every setting the camera offers, grouped by the camera's own
        sections (the "All camera settings" list under the main ones). The
        main settings are left out (they're already in the panel); buttons
        (one-shot actions) are left out; settings the engine drives itself
        come back marked "managed" so the window shows them read-only."""
        main = {s["name"] for s in (self.settings_snapshot or [])}
        if not main:
            main = {n for cands, _ in SETTINGS_KEYS for n in cands}
        cfg = cam.get_config()
        sections: list[dict] = []

        def describe(w) -> dict | None:
            try:
                wtype = w.get_type()
                name = w.get_name()
            except gp.GPhoto2Error:
                return None
            if wtype == _W_BUTTON or not name or name in main:
                return None
            try:
                label = w.get_label() or name
            except gp.GPhoto2Error:
                label = name
            try:
                readonly = bool(w.get_readonly())
            except gp.GPhoto2Error:
                readonly = False
            try:
                current = _json_value(w.get_value())
            except gp.GPhoto2Error:
                current = None
            info = {"name": name, "label": label, "current": current, "readonly": readonly,
                    "managed": name in MANAGED_SETTINGS, "kind": "text", "choices": [], "range": None}
            if wtype in (_W_RADIO, _W_MENU):
                info["kind"] = "choice"
                try:
                    info["choices"] = [str(w.get_choice(i)) for i in range(w.count_choices())]
                except gp.GPhoto2Error:
                    info["kind"] = "text"
            elif wtype == _W_RANGE:
                info["kind"] = "range"
                try:
                    lo, hi, step = w.get_range()
                    info["range"] = {"min": lo, "max": hi, "step": step}
                except gp.GPhoto2Error:
                    pass
            elif wtype == _W_TOGGLE:
                info["kind"] = "toggle"
            elif wtype == _W_DATE:
                info["kind"] = "date"
            return info

        def walk(w, section: dict | None):
            try:
                n = w.count_children()
            except gp.GPhoto2Error:
                return
            for i in range(n):
                try:
                    child = w.get_child(i)
                    ctype = child.get_type()
                except gp.GPhoto2Error:
                    continue
                if ctype in (_W_WINDOW, _W_SECTION):
                    try:
                        label = child.get_label() or child.get_name()
                    except gp.GPhoto2Error:
                        label = "Settings"
                    sec = {"name": child.get_name(), "label": label, "settings": []}
                    sections.append(sec)
                    walk(child, sec)
                else:
                    info = describe(child)
                    if info is None:
                        continue
                    if section is None:
                        section = {"name": "other", "label": "Other", "settings": []}
                        sections.append(section)
                    section["settings"].append(info)

        walk(cfg, None)
        sections = [sec for sec in sections if sec["settings"]]
        log.info("all settings: %d sections, %d settings", len(sections),
                 sum(len(sec["settings"]) for sec in sections))
        return sections

    def _set_one_setting(self, cam: gp.Camera, name: str, value):
        """Set a single setting and read back the camera's ACTUAL
        resulting value rather than assuming the requested value took
        effect -- per spec ("do not assume command succeeded; confirm
        resulting value from camera")."""
        used_single_config = False
        try:
            widget = cam.get_single_config(name)
            used_single_config = True
        except (gp.GPhoto2Error, AttributeError):
            try:
                cfg = cam.get_config()
                widget = cfg.get_child_by_name(name)
            except gp.GPhoto2Error as e:
                self._emit({
                    "type": "error",
                    "message": f"Setting '{name}' is not available on this camera.",
                    "detail": str(e),
                })
                return

        try:
            widget.set_value(value)
        except TypeError:
            # RADIO widgets here generally want a string; numeric RANGE
            # widgets (e.g. color temperature) want a float/int, but the
            # browser always sends a string from a text/number input --
            # try the plausible conversions before giving up.
            set_ok = False
            candidates = [str(value)]
            try:
                candidates.append(float(value))
            except (TypeError, ValueError):
                pass
            try:
                candidates.append(int(float(value)))
            except (TypeError, ValueError):
                pass
            for candidate in candidates:
                try:
                    widget.set_value(candidate)
                    set_ok = True
                    break
                except TypeError:
                    continue
            if not set_ok:
                self._emit({
                    "type": "error",
                    "message": f"Could not set '{name}' to '{value}' (unexpected value type).",
                })
                return

        try:
            if used_single_config:
                cam.set_single_config(name, widget)
            else:
                cam.set_config(cfg)
        except (gp.GPhoto2Error, AttributeError) as e:
            self._emit({
                "type": "error",
                "message": f"Camera rejected the new value for '{name}'.",
                "detail": str(e),
            })
            return

        # Confirm what the camera actually ended up with -- re-read
        # rather than assume the write took effect as requested.
        actual = self._read_one_setting(cam, [name], name)
        self._emit({
            "type": "setting_changed",
            "name": name,
            "value": actual["current"] if actual else None,
            "requested": value,
        })
        return actual["current"] if actual else None

    def _attempt_connect(self):
        """Open a session just long enough to confirm the camera and read
        its model/battery/baseline file listing, then close it immediately.

        NOTE: this is deliberately back to session-per-operation. A
        persistent-session version was tried (opened once, kept open
        across every scan/capture) specifically to fix the "gets slower
        as the session grows" problem, on the theory that libgphoto2's
        internal per-Camera-object filesystem cache would help. It did
        NOT help -- it broke detection completely. Confirmed on hardware:
        every scan reported "0 known, full=True" forever, even after 8
        successful captures, each scan completing in ~0.01s -- far too
        fast to be a real USB query. That's libgphoto2 caching the FIRST
        (empty) listing internally and replaying it from memory on every
        subsequent call on that same object, never re-querying the
        camera. A fresh gp.Camera() per operation has no stale cache to
        return, which is why session-per-operation actually works, just
        slower as file count grows. Don't retry the persistent-session
        idea without first finding a real cache-invalidation API (e.g.
        something equivalent to gp_filesystem_reset) -- simply reusing
        the Camera object is actively wrong, not just unhelpful.
        """
        self._clear_macos_camera_helpers()
        try:
            cam = gp.Camera()
            cam.init()
        except gp.GPhoto2Error as e:
            self.connected = False
            self._active_folder = None
            self._scans_since_full_rescan = 0
            self._pending_raw = []
            self._pending_raw_owner = {}
            self._last_free_kbytes = None
            log.debug("Connect probe failed (expected while camera is unplugged): %s", e)
            return

        try:
            self.model = self._read_model(cam)
            self.last_battery = self._read_battery(cam)
            try:
                self._known_files = set(self._list_files_recursive(cam, "/"))
            except gp.GPhoto2Error as e:
                log.warning("Baseline file listing failed: %s", e)
                self._known_files = set()
            # This is the key step -- see _release_control_mode docstring.
            self._release_control_mode(cam)
            self._ensure_capture_target_card(cam)
            self._apply_image_review(cam)
            self.settings_snapshot = self._read_settings_snapshot(cam)
            self.connected = True
        except Exception:
            log.error("Unexpected error during connect probe:\n%s", traceback.format_exc())
            self.connected = False
            self._active_folder = None
            self._scans_since_full_rescan = 0
            self._pending_raw = []
            self._pending_raw_owner = {}
            self._last_free_kbytes = None
        finally:
            self._safe_exit(cam)

        if self.connected:
            self._emit({
                "type": "camera_status",
                "status": "READY",
                "model": self.model,
                "battery": self.last_battery,
            })
            self._emit({"type": "camera_settings", "settings": self.settings_snapshot})
            self._emit_lcd_review()

    def _read_model(self, cam: gp.Camera) -> str:
        try:
            return cam.get_abilities().model
        except gp.GPhoto2Error:
            return "Unknown Nikon camera"

    def _read_battery(self, cam: gp.Camera):
        try:
            widget = cam.get_single_config("batterylevel")
            return widget.get_value()
        except (gp.GPhoto2Error, AttributeError):
            pass
        try:
            widget = cam.get_config().get_child_by_name("batterylevel")
            return widget.get_value()
        except gp.GPhoto2Error:
            return None

    def _process_new_files(self, cam: gp.Camera, new_files):
        """Shared by polling scans and events mode. JPEGs are downloaded now (the
        preview needs them); RAWs are queued and copied once shooting pauses (see
        _raw_drain_allowed) -- unless a RAW comes with no JPEG (RAW-only
        shooting), in which case it is downloaded now and shown from the JPEG
        the camera embeds in it."""
        self._last_shot_activity = time.time()
        memory = [k for k in new_files if k[0] == "/"]
        if memory and self.destination != "computer":
            self._lv_recheck = True
            log.warning("SAVE TO %s, but %d file(s) arrived from the camera's memory (live view switches the "
                        "camera to recording there): saved on the computer only", self.destination.upper(), len(memory))
            if not self._lv_media_warned:
                self._lv_media_warned = True
                self._emit({"type": "notice", "message": "A shot went to the camera's memory instead of its card "
                            "(live view had switched it). It's saved on the computer (CT_ name); SAVE TO is being "
                            "put back."})
        if memory:
            # Camera memory (SAVE TO COMPUTER): strict order, collected at once (see _drain_memory)
            for k in memory:
                if k not in self._mem_queue:
                    self._mem_queue.append(k)
            new_files = [k for k in new_files if k[0] != "/"]
            self._drain_memory(cam)
            if not new_files:
                return
        jpeg_files = [(f, n) for f, n in new_files if os.path.splitext(n)[1].lower() not in RAW_EXTENSIONS]
        raw_files = [(f, n) for f, n in new_files if os.path.splitext(n)[1].lower() in RAW_EXTENSIONS]
        for f, n in raw_files:  # where each RAW sits on the card (COPY RATED RAWS)
            if f != "/":
                self.registry.get_or_create(self._base_of(f, n)).card_raw = (f, n)

        jpeg_bases = {self._base_of(f, n) for f, n in jpeg_files}
        if jpeg_files:
            self._raw_only_mode = False
            # RAWs that were waiting for a JPEG and just got one: ordinary RAWs
            for key in [k for k in self._raw_candidates if self._base_of(*k) in jpeg_bases]:
                del self._raw_candidates[key]
                raw_files.append(key)

        ordinary = []
        for f, n in raw_files:
            base = self._base_of(f, n)
            cap = self.registry.find(base)
            if base in jpeg_bases or (cap is not None and (cap.jpeg_path or cap.jpeg_pending)):
                ordinary.append((f, n))
            elif (f, n) not in self._raw_candidates:
                self._raw_candidates[(f, n)] = time.time()
        # Mark RAWs as pending BEFORE any JPEG event goes out, so the UI can
        # show "RAW waiting" on the very first thumbnail.
        self._queue_raw_normally(ordinary)

        if jpeg_files:
            log.info("new: %d JPEG(s): %s", len(jpeg_files), [n for _, n in jpeg_files])
            for item in sorted(jpeg_files, key=lambda f: f[1]):
                if item not in self._pending_jpeg:
                    # Tie the JPEG to its shot (and session folder) now, so one that is
                    # still waiting when "Start new session" is pressed stays with its
                    # own session.
                    owner = self.registry.get_or_create(self._base_of(*item))
                    owner.jpeg_pending = True
                    if owner.dest_dir is None:
                        owner.dest_dir = self._dest_dir_provider()
                    self._pending_jpeg_owner[item] = owner
                    self._pending_jpeg.append(item)
            self._download_pending_jpegs(cam, force=self._mode != "events")
        if self._raw_candidates and self._raw_only_mode:
            self._promote_raw_candidates(cam)

    # ---------------------------------------------------------------- safety net: retries

    _RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0, 60.0)
    _RETRY_MAX_CARD = 12   # ~5 minutes; the file is still safe on the card after that

    def _schedule_retry(self, cam, key, kind, owner):
        """A download failed: try again later (whole file, backing off). Files
        in the camera's memory ("computer") are retried for as long as the
        camera is connected; card files ~5 minutes, then listed as still on the
        card and recovered at the next connection (see the journal)."""
        n = self._retry_attempts.get(key, 0) + 1
        self._retry_attempts[key] = n
        self._whole_only.add(key)
        reason = self._last_fetch_error or "unknown error"
        name = self._display_name(*key)
        in_memory = key[0] == "/"
        if not in_memory and n >= self._RETRY_MAX_CARD:
            info = {"kind": kind, "owner": owner, "reason": reason, "size": self._expected_size(cam, *key)}
            self._given_up[key] = info
            self._retry.pop(key, None)
            log.error("safety net: %s still not copied after %d tries (%s) -- it stays on the card; "
                      "listed for recovery at the next connection", name, n, reason)
            self._emit({"type": "error", "message": f"{name} could not be copied after {n} tries ({reason}). "
                        "It is still on the camera's card; the app will try again next time it connects."})
            self._save_journal()
        else:
            delay = self._RETRY_DELAYS[min(n - 1, len(self._RETRY_DELAYS) - 1)]
            self._retry[key] = {"kind": kind, "owner": owner, "due": time.time() + delay, "reason": reason}
            log.warning("safety net: %s transfer failed (%s) -- retry %d in %.1fs", name, reason, n, delay)
        self._emit_transfer_status(name=name, reason=reason, attempt=n)

    def _retry_given_up(self, why: str):
        """Give every file that ran out of tries a fresh set of tries, now."""
        if not self._given_up:
            return
        names = [self._display_name(*k) for k in self._given_up]
        log.info("safety net: trying %d file(s) again (%s): %s", len(names), why, names)
        now = time.time()
        for key, info in self._given_up.items():
            self._retry_attempts[key] = 0
            self._retry[key] = {"kind": info.get("kind", "jpeg"), "owner": info.get("owner"),
                                "due": now, "reason": info.get("reason", "")}
        self._given_up = {}
        self._save_journal()
        self._emit_transfer_status()

    def _retry_succeeded(self, key):
        n = self._retry_attempts.pop(key, 0)
        self._whole_only.discard(key)
        self._retry.pop(key, None)
        self._given_up.pop(key, None)
        if self._journal_path().exists():
            self._save_journal()  # keep the "not copied yet" list current
        # (after RETRY the count restarts at 0, so any tracked file counts)
        name = self._display_name(*key)
        log.info("safety net: %s copied on try %d", name, n + 1)
        self._emit_transfer_status(recovered=name)

    def _process_retries(self, cam) -> bool:
        """Put downloads whose retry time has come back in line. True if any."""
        if not self._retry:
            return False
        now = time.time()
        due = [(k, r) for k, r in self._retry.items() if r["due"] <= now]
        if not due:
            return False
        jpegs = False
        for key, r in due:
            del self._retry[key]
            if r["kind"] == "raw":
                if key not in self._pending_raw:
                    self._pending_raw.insert(0, key)
                    if r["owner"] is not None:
                        self._pending_raw_owner[key] = r["owner"]
            else:
                if key not in self._pending_jpeg:
                    self._pending_jpeg.append(key)
                    self._pending_jpeg_owner[key] = r["owner"]
                    if r["kind"] == "rawprimary":
                        self._raw_primary.add(key)
                jpegs = True
        if jpegs:
            self._download_pending_jpegs(cam, force=True)
        return True

    def _emit_transfer_status(self, name=None, reason=None, attempt=None, recovered=None):
        self._emit({"type": "transfer_status",
                    "retrying": len(self._retry) + (len(self._mem_queue) if self._mem_failing_since else 0),
                    "stuck": sorted(self._display_name(*k) for k in self._given_up),
                    "name": name, "reason": reason, "attempt": attempt, "recovered": recovered})

    # ---- journal: files not copied when the app quit, recovered next time ----

    @staticmethod
    def _journal_path() -> Path:
        d = Path.home() / "Library" / "Application Support" / "CameraTether"
        return d / "not_yet_copied.json"

    def _save_journal(self, extra: list | None = None):
        """Card files the app hasn't got yet (and wants), with the session
        folder they belong in. Written whenever that list changes and at quit."""
        import json
        entries = []
        for key, info in list(self._given_up.items()) + [(k, r) for k, r in self._retry.items()] + (extra or []):
            if key[0] == "/":
                continue  # camera memory doesn't survive a reconnect
            owner = info.get("owner")
            entries.append({"folder": key[0], "name": key[1], "kind": info.get("kind", "jpeg"),
                            "size": info.get("size"),
                            "dest": str(owner.dest_dir) if owner is not None and owner.dest_dir else None})
        path = self._journal_path()
        try:
            if entries:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".part")
                tmp.write_text(json.dumps(entries, indent=1))
                os.replace(tmp, path)
            elif path.exists():
                path.unlink()
        except OSError as e:
            log.warning("safety net: couldn't write %s (%s)", path, e)

    def _recover_from_journal(self, cam):
        """At connect: files from last time that were never copied. Only if the
        same file is still on the card (same place, same size)."""
        import json
        path = self._journal_path()
        if not path.exists():
            return
        try:
            entries = json.loads(path.read_text())
        except (OSError, ValueError):
            return
        recovered, missing = [], []
        for e in entries:
            key = (e["folder"], e["name"])
            size = self._expected_size(cam, *key)
            if size is None or (e.get("size") and e["size"] != size):
                missing.append(e["name"])
                continue
            base = os.path.splitext(e["name"])[0]
            owner = file_manager.Capture(capture_id=f"recovered-{base}", base_name=base, captured_at=time.time(),
                                         dest_dir=Path(e["dest"]) if e.get("dest") else None)
            kind = "raw" if e.get("kind") == "raw" else "jpeg"
            if kind == "raw":
                self._pending_raw.append(key)
                self._pending_raw_owner[key] = owner
            else:
                self._pending_jpeg.append(key)
                self._pending_jpeg_owner[key] = owner
            recovered.append(e["name"])
        try:
            path.unlink()
        except OSError:
            pass
        if recovered:
            log.info("safety net: recovering %d file(s) not copied last time: %s", len(recovered), recovered)
            self._emit({"type": "notice", "message": f"Copying {len(recovered)} file(s) that weren't copied last "
                        f"time into their original session folder: {', '.join(recovered[:6])}"
                        + ("…" if len(recovered) > 6 else "")})
            self._emit_raw_queue()
        if missing:
            log.warning("safety net: %d file(s) from last time are no longer on this card: %s", len(missing), missing)
            self._emit({"type": "error", "message": f"{len(missing)} file(s) not copied last time aren't on this "
                        f"card any more (different card?): {', '.join(missing[:6])}"})

    # ---------------------------------------------------------------- live view
    #
    # The D810 sends a small JPEG of what its sensor sees (640x424 -- bigger
    # sizes (VGA/XGA choice) exist only on the D850 / Z bodies) through
    # libgphoto2's capture_preview(). What that call does on a Nikon
    # (ptp2/library.c, camera_capture_preview) matters here:
    #   * if live view is off it switches the camera to PC mode, sets
    #     RecordingMedia = SDRAM (!) and starts live view; a shot taken during
    #     live view interrupts it, and the next call starts it again -- setting
    #     SDRAM again. So whenever live view (re)starts, SAVE TO is put back
    #     (_lv_restore_destination); a shot that still slipped into the
    #     camera's memory is saved to the computer like any SAVE TO COMPUTER
    #     shot, never lost.
    #   * the camera is in PC mode while live view runs, so handing control
    #     back (which would end live view) waits until live view stops.
    # Frames are grabbed between camera events (and between the pieces of a
    # download) and handed to the window over HTTP (/liveview.jpg, main.py).

    def get_liveview_frame(self, after_seq: int, timeout: float = 1.0):
        """(seq, jpeg) of the newest frame newer than after_seq, waiting up to
        `timeout`; None if there's none (or live view is off)."""
        with self._lv_cond:
            if self._lv_seq <= after_seq and self._lv_on:
                self._lv_cond.wait_for(lambda: self._lv_seq > after_seq or not self._lv_on, timeout)
            if self._lv_on and self._lv_seq > after_seq and self._lv_frame is not None:
                return self._lv_seq, self._lv_frame, self._lv_focus
            return None

    @property
    def liveview_active(self) -> bool:
        return self._lv_on

    _lv_in_step = False

    def _lv_set(self, on: bool):
        if on == self._lv_on:
            self._emit({"type": "liveview", "state": ("on" if self._lv_running else "starting") if on else "off"})
            return
        if on:
            if not self.connected or self._cam is None:
                self._emit({"type": "liveview", "state": "off", "reason": "Connect the camera first."})
                return
            self._lv_on = True
            self._lv_running = False
            self._lv_fail_since = None
            self._lv_next_at = 0.0
            self._lv_recheck = True
            self._lv_reapplied = []
            self._lv_media_conflict = False
            log.info("live view: starting")
            self._emit({"type": "liveview", "state": "starting"})
            return
        self._lv_on = False
        with self._lv_cond:
            self._lv_cond.notify_all()
        if self._cam is not None and self._lv_running:
            self._lv_end(self._cam)
        self._lv_running = False
        log.info("live view: off")
        self._emit({"type": "liveview", "state": "off"})

    def _lv_end(self, cam: gp.Camera):
        try:
            widget = cam.get_single_config("viewfinder")
            widget.set_value(0)
            cam.set_single_config("viewfinder", widget)
        except (gp.GPhoto2Error, AttributeError, TypeError, ValueError) as e:
            log.info("live view: end command not accepted (%s)", e)
        self._lv_running = False
        # libgphoto2 left the camera in PC mode and recording to its memory: put
        # SAVE TO back now, and control back to the camera at the next housekeeping.
        self._lv_restore_destination(cam, force=True)
        self._pc_mode_suspected = True

    def _lv_shutdown(self):
        if self._lv_on or self._lv_running:
            self._lv_on = False
            with self._lv_cond:
                self._lv_cond.notify_all()
            if self._cam is not None and self._lv_running:
                try:
                    self._lv_end(self._cam)
                    self._release_control_mode(self._cam, quiet=True)
                except Exception:
                    log.error("live view: ending it at quit failed:\n%s", traceback.format_exc())

    def _lv_restore_destination(self, cam: gp.Camera, force: bool = False):
        """Put recording back on the card if live view switched it to the
        camera's memory. A shot taken during live view restarts it (and so
        switches it again): that's expected. Only if putting the card back
        itself keeps knocking live view over, with no shots involved, does the
        app stop fighting it."""
        if self.destination == "computer":
            return  # the camera's memory is what SAVE TO COMPUTER wants anyway
        if self._lv_media_conflict and not force:
            return
        try:
            current = str(cam.get_single_config("recordingmedia").get_value())
        except (gp.GPhoto2Error, AttributeError):
            return
        if current.lower().startswith("card"):
            return
        now = time.time()
        if now - self._last_shot_activity > 3.0 and not force:
            self._lv_reapplied = [t for t in self._lv_reapplied if now - t < 15.0] + [now]
        if len(self._lv_reapplied) >= 3 and not force:
            self._lv_media_conflict = True
            log.warning("live view: the camera keeps switching back to its memory -- leaving it while live view runs")
            self._emit({"type": "notice", "message": "With live view on, this camera records to its memory: shots "
                        "taken now are saved on the computer only (CT_ names). SAVE TO returns when live view stops."})
            return
        self._set_choice(cam, "recordingmedia", ("card",))

    def _lv_step(self, cam: gp.Camera):
        """Grab one live view frame if it's time for one."""
        now = time.time()
        if now < self._lv_next_at or self._lv_in_step:
            return
        max_fps = float(getattr(config, "LIVEVIEW_MAX_FPS", 30))
        self._lv_next_at = now + 1.0 / max(1.0, max_fps)
        self._lv_in_step = True
        try:
            t0 = time.time()
            focus_info = None
            use_raw = (self._lv_raw is not None and self._lv_running and not self._lv_recheck)
            if use_raw:
                code, raw = self._lv_raw.get_data(ptp_raw.PTP_OC_NIKON_GetLiveViewImg)
                if code != ptp_raw.PTP_RC_OK or not raw:
                    if code not in (ptp_raw.PTP_RC_NIKON_NotLiveView, ptp_raw.PTP_RC_DeviceBusy, 0xA004, 0x2001):
                        log.warning("live view: direct frame request failed (%#06x) -- back to the library's "
                                    "frames for this connection (no focus point display)", code)
                        self._lv_raw = None
                        self._lv_raw_state = "off"
                        self._lv_focus = None
                    self._lv_failed(f"camera answered {code:#06x}")  # next frame through libgphoto2 (restarts it)
                    return
                data, focus_info = ptp_raw.parse_nikon_liveview(raw)
                if data is None:
                    self._lv_failed("no picture in the camera's answer")
                    return
            else:
                probe = before = None
                if self._lv_running and self._lv_raw_state == "untested" and getattr(config, "LIVEVIEW_FOCUS_POINT", True):
                    try:
                        probe = ptp_raw.RawSession(cam)
                    except Exception as e:  # never let the probe break live view
                        probe = None
                        self._lv_raw_state = "off"
                        log.info("live view: focus point display unavailable (%s)", e)
                    if probe is not None and not probe.ok:
                        self._lv_raw_state = "off"
                        log.info("live view: focus point display unavailable (%s)", probe.reason)
                        probe = None
                    if probe is not None:
                        before = probe.transaction_id
                try:
                    cam_file = cam.capture_preview()
                    data = bytes(memoryview(cam_file.get_data_and_size()))
                except gp.GPhoto2Error as e:
                    self._lv_failed(str(e) or type(e).__name__)
                    return
                if probe is not None:
                    if probe.verify(before):
                        self._lv_raw = probe
                        self._lv_raw_state = "on"
                        log.info("live view: reading frames directly (focus point display on)")
                    else:
                        self._lv_raw_state = "off"
                        log.info("live view: focus point display unavailable (%s)", probe.reason)
            took = time.time() - t0
            if data[:2] != b"\xff\xd8":
                self._lv_failed("no picture in the camera's answer")
                return
            first = not self._lv_running
            if first or (took > 0.35 and not use_raw):
                self._lv_recheck = True  # live view (re)started: libgphoto2 set RecordingMedia again
            if self._lv_recheck:
                self._lv_recheck = False
                self._lv_restore_destination(cam)
            self._lv_fail_since = None
            with self._lv_cond:
                self._lv_frame = data
                if use_raw:
                    self._lv_focus = focus_info
                elif self._lv_focus is not None and time.time() - self._lv_focus.get("t", 0) > 1.0:
                    self._lv_focus = None  # (a frame through libgphoto2 carries none: keep the last briefly)
                if self._lv_focus is not None and use_raw:
                    self._lv_focus["t"] = time.time()
                self._lv_seq += 1
                self._lv_cond.notify_all()
            if first:
                self._lv_running = True
                log.info("live view: on (%d KB frames, first one in %.2fs)", len(data) // 1024, took)
                self._emit({"type": "liveview", "state": "on", "zoomChoices": self._lv_zoom_choices(cam)})
            if self._lv_raw_state in ("on", "off") and not getattr(self, "_lv_raw_announced", False):
                self._lv_raw_announced = True
                self._emit({"type": "liveview_focus_support", "available": self._lv_raw_state == "on"})
            self._lv_frames_since += 1
            if now - self._lv_stats_at >= 2.0:
                if self._lv_stats_at:
                    fps = self._lv_frames_since / (now - self._lv_stats_at)
                    log.debug("live view: %.1f frames/s", fps)
                self._lv_stats_at = now
                self._lv_frames_since = 0
        finally:
            self._lv_in_step = False

    def _lv_failed(self, err: str):
        now = time.time()
        self._lv_recheck = True
        self._lv_next_at = now + 0.1
        if self._lv_fail_since is None:
            self._lv_fail_since = now
            log.info("live view: no frame (%s) -- trying again", err)
        self._lv_last_error = err
        busy_with_shot = (now - self._last_shot_activity < 3.0) or self._has_pending_captures()
        give_up = float(getattr(config, "LIVEVIEW_GIVE_UP_SEC", 5.0))
        if now - self._lv_fail_since >= give_up and not busy_with_shot:
            log.warning("live view: no frames for %.0fs (%s) -- turning it off", now - self._lv_fail_since, err)
            was_running = self._lv_running
            self._lv_set(False)
            self._emit({"type": "error", "message": (
                "Live view stopped: the camera stopped sending pictures." if was_running else
                "Live view didn't start. The camera must be in P, S, A or M (not a scene mode or AUTO), "
                "with no menu open and the mirror not locked up. If the camera is set to record to a card, "
                "there must be one in it.") + f" ({err})"})

    def _lv_zoom_choices(self, cam: gp.Camera):
        try:
            widget = cam.get_single_config("liveviewimagezoomratio")
            choices = [widget.get_choice(i) for i in range(widget.count_choices())]
            # libgphoto2 lists the in-between steps it has no name for as
            # "Unknown value 0001"...: leave those out (FIT / 25 / 50 / 100 / 200 %).
            choices = [c for c in choices if not str(c).lower().startswith("unknown")]
            return {"choices": choices, "value": widget.get_value()}
        except (gp.GPhoto2Error, AttributeError, TypeError, ValueError):
            return None

    def _lv_set_zoom(self, value: str):
        if not self._lv_running or self._cam is None:
            return
        try:
            widget = self._cam.get_single_config("liveviewimagezoomratio")
            widget.set_value(value)
            self._cam.set_single_config("liveviewimagezoomratio", widget)
            log.info("live view: zoom %s", value)
            self._emit({"type": "liveview_zoom", "value": value})
        except (gp.GPhoto2Error, AttributeError, TypeError, ValueError) as e:
            log.info("live view: zoom %s refused (%s)", value, e)
            self._emit({"type": "notice", "message": f"The camera didn't accept live view zoom {value}."})

    def _lv_move_af(self, fx: float, fy: float, then_af: bool):
        """Move the camera's focus point to a spot on the live picture (fx, fy
        = 0..1 across / down), in the camera's own live view coordinates."""
        info = self._lv_focus
        if not self._lv_running or self._cam is None or not info:
            self._emit({"type": "liveview_afpoint", "ok": False,
                        "detail": "The focus point position isn't available from this camera."})
            return
        W, H, w, h = info["W"], info["H"], info["w"], info["h"]
        x = int(round(min(max(fx, 0.0), 1.0) * W))
        y = int(round(min(max(fy, 0.0), 1.0) * H))
        x = min(max(x, w // 2), W - w // 2)  # keep the whole box on the picture
        y = min(max(y, h // 2), H - h // 2)
        try:
            widget = self._cam.get_single_config("changeafarea")
            widget.set_value(f"{x}x{y}")
            self._cam.set_single_config("changeafarea", widget)
            log.info("live view: focus point -> %dx%d (of %dx%d)", x, y, W, H)
            self._emit({"type": "liveview_afpoint", "ok": True})
        except (gp.GPhoto2Error, AttributeError, TypeError, ValueError) as e:
            log.info("live view: moving the focus point refused (%s)", e)
            self._emit({"type": "liveview_afpoint", "ok": False,
                        "detail": "The camera didn't accept the new focus point (some AF-area modes, such as "
                                  "face-priority or wide auto, choose it themselves)."})
            return
        self._lv_next_at = 0.0
        if then_af:
            self._lv_autofocus()

    def _lv_autofocus(self):
        if not self._lv_running or self._cam is None:
            self._emit({"type": "notice", "message": "Autofocus works while live view is on."})
            return
        t0 = time.time()
        try:
            widget = self._cam.get_single_config("autofocusdrive")
            widget.set_value(1)
            self._cam.set_single_config("autofocusdrive", widget)
            log.info("live view: autofocus done in %.2fs", time.time() - t0)
            self._emit({"type": "liveview_af", "ok": True})
        except (gp.GPhoto2Error, AttributeError, TypeError, ValueError) as e:
            log.info("live view: autofocus failed (%s)", e)
            self._emit({"type": "liveview_af", "ok": False, "detail": str(e)})
        self._lv_next_at = 0.0

    # ---------------------------------------------------------------- camera memory (SAVE TO COMPUTER)
    #
    # How shots kept in the camera's memory (SAVE TO COMPUTER, no card) reach us.
    # This is what libgphoto2 really does (ptp2/library.c, camera_wait_for_event,
    # PTP_EC_Nikon_ObjectAddedInSDRAM): when wait_for_event() reads the camera's
    # "new image in memory" announcement, it DOWNLOADS that image right there
    # (which frees it in the camera), names it capt0000.jpg / capt0001.nef... by
    # its format, keeps the data in its file cache and only then reports
    # FILE_ADDED. file_get() of a capt* name is served from that cache. But the
    # cache holds only 2-3 pictures (libgphoto2 setting "cached-images",
    # default 2): during a burst, more announcements were read (each one
    # downloading another image) before 4.8.2 asked for the first -- the first
    # was dropped from the cache, the camera no longer had it, and 4.8.2 kept
    # asking for it (15 s a turn, not reading the camera meanwhile) -> the flow
    # stopped, the camera's buffer filled and the shutter locked.
    # So now (4.8.3):
    #   * every capt* file is copied out of the cache IMMEDIATELY after the
    #     wait_for_event() call that announced it, before the next one
    #     (_grab_mem), and then dropped from the cache (a delete of a capt*
    #     file sends nothing to the camera -- it only frees the memory);
    #   * the cache is also raised to 8 pictures where the library allows it;
    #   * a file that was somehow not copied in time is gone from the camera and
    #     cannot be asked for again: it is reported by name and the queue moves
    #     on -- it never blocks the shots behind it;
    #   * files are recognised as JPEG / RAW by their contents and paired by
    #     order (a JPEG and a RAW in a row = one shot), named CT_0001.JPG / .NEF ...

    @staticmethod
    def _kind_of(data: bytes) -> str:
        if data[:2] == b"\xff\xd8":
            return "JPG"
        if data[:4] in (b"II*\x00", b"MM\x00*"):
            return "NEF"
        return "BIN"

    def _grab_mem(self, cam: gp.Camera, key) -> None:
        """Copy a just-announced camera-memory file out of libgphoto2's cache
        (no camera traffic: it was downloaded inside wait_for_event)."""
        folder, name = key
        if key in self._mem_data:
            return
        try:
            cam_file = cam.file_get(folder, name, gp.GP_FILE_TYPE_NORMAL)
            data = bytes(bytearray(cam_file.get_data_and_size()))
        except gp.GPhoto2Error as e:
            log.error("camera memory: %s could not be read from the library's cache right after it "
                      "was announced (%s)", name, e)
            return
        if not data:
            log.error("camera memory: %s was empty in the library's cache", name)
            return
        self._mem_data[key] = data
        try:
            cam.file_delete(folder, name)  # capt*: frees libgphoto2's cached copy, no camera command
        except gp.GPhoto2Error:
            pass

    def _mem_take(self, cam: gp.Camera | None, key) -> bytes | None:
        data = self._mem_data.pop(key, None)
        if data is not None or cam is None:
            return data
        # Not grabbed when announced (shouldn't happen): it may still be cached.
        for attempt in range(2):
            self._grab_mem(cam, key)
            data = self._mem_data.pop(key, None)
            if data is not None:
                return data
            time.sleep(0.05)
        return None

    def _mem_report_lost(self, key):
        self._mem_lost += 1
        name = key[1]
        log.error("camera memory: %s is no longer available (dropped from libgphoto2's cache before it "
                  "was copied) -- %d lost this session", name, self._mem_lost)
        self._emit({"type": "error", "message": f"A file from the camera's memory ({name}) could not be copied "
                    f"and is lost ({self._mem_lost} this session). Shooting continues; please send the log."})

    def _drain_memory(self, cam: gp.Camera | None, final: bool = False):
        """Save everything announced from the camera's memory, oldest first.
        Never blocks: the data was already copied when it was announced."""
        if self._mem_draining:
            return  # (already inside: it picks up the new ones itself)
        self._mem_draining = True
        try:
            while self._mem_queue:
                key = self._mem_queue.pop(0)
                t_start = time.time()
                announced = self._announced_at.pop(key, None)
                data = self._mem_take(cam, key)
                if data is None:
                    self._mem_report_lost(key)
                    continue
                self._mem_received(key, data, announced, t_start, time.time())
                # anything announced meanwhile joins the queue (and is grabbed) before the next one
                if final or cam is None or self._cam is None:
                    continue
                more = self._collect_events(cam, 1)
                if more is None:
                    return
                for k in more:
                    if k[0] == "/" and k not in self._mem_queue:
                        self._mem_queue.append(k)
                    elif k[0] != "/":
                        self._event_backlog.append(k)
            if self._mem_hold is not None and (final or time.time() - self._mem_hold["t"] > 0.5):
                self._mem_release_hold(raw_only=True)
        finally:
            self._mem_draining = False

    def _mem_new_shot(self):
        self._sdram_counter += 1
        base = f"{getattr(config, 'MEMORY_PREFIX', 'CT')}_{self._sdram_counter:04d}"
        cap = self.registry.get_or_create(base)
        if cap.dest_dir is None:
            cap.dest_dir = self._dest_dir_provider()
        self._mem_shot = {"base": base, "kinds": set(), "capture": cap}
        return self._mem_shot

    def _mem_received(self, key, data, announced, t_start, t_end):
        kind = self._kind_of(data)
        shot = self._mem_shot
        if shot is None or kind in shot["kinds"] or kind == "BIN":
            if self._mem_hold is not None:
                self._mem_release_hold(raw_only=True)  # a RAW with no JPEG after it
            shot = self._mem_new_shot()
        shot["kinds"].add(kind)
        cap = shot["capture"]
        name = f"{shot['base']}.{kind}"
        timing = self._make_timing(key, announced, t_start, t_end, data)
        log.info("camera memory: %s received as %s (%.1f MB, %.2fs)", key[1], name, len(data) / 1e6, t_end - t_start)
        if kind == "JPG":
            self._mem_raw_only = False
            cap.jpeg_pending = True
            self._submit_for_preview(name, data, t_start, None, cap, timing=timing)
            if self._mem_hold is not None and self._mem_hold["capture"] is cap:
                self._mem_release_hold(raw_only=False)
        elif kind == "NEF":
            if "JPG" in shot["kinds"]:
                self._save_mem_raw(name, data, t_start, cap)
            elif self._mem_raw_only:
                cap.jpeg_pending = True
                self._submit_for_preview(name, data, t_start, None, cap, timing=timing, raw_primary=True)
            else:
                # Its JPEG may be next in line: wait for it (the RAW is safe in memory here)
                self._mem_hold = {"name": name, "data": data, "t": time.time(), "t_start": t_start,
                                  "capture": cap, "timing": timing}
        else:
            # Not a JPEG or a RAW we know: keep it anyway, never discard camera data
            self._save_mem_raw(f"{shot['base']}.BIN", data, t_start, cap)

    def _mem_release_hold(self, raw_only: bool):
        h, self._mem_hold = self._mem_hold, None
        if h is None:
            return
        if raw_only:
            self._mem_raw_only = True
            h["capture"].jpeg_pending = True
            self._submit_for_preview(h["name"], h["data"], h["t_start"], None, h["capture"],
                                     timing=h["timing"], raw_primary=True)
        else:
            self._save_mem_raw(h["name"], h["data"], h["t_start"], h["capture"])

    def _save_mem_raw(self, name, data, t_detected, capture):
        # Through the same in-order pipeline as the JPEGs: its "RAW saved" news
        # must reach the window after its JPEG's (4.8.3: both now arrive within
        # milliseconds, and the JPEG's older news would hide the RAW).
        with self._order_lock:
            seq = self._next_seq
            self._next_seq += 1

        def save():
            out: list[dict] = []
            try:
                self._save_and_register(name, data, t_detected, None, capture, out=out)
            except Exception:
                log.error("saving %s failed:\n%s", name, traceback.format_exc())
                out.append({"type": "error", "message": f"{name} could not be saved."})
            finally:
                self._emit_in_order(seq, out)
        fut = self._preview_executor.submit(save)
        fut.add_done_callback(self._log_future_error)

    def _make_timing(self, key, announced, t_start, t_end, data):
        trigger = None
        if announced is not None:
            cands = [t for t in self._trigger_times if 0 <= announced - t < 5.0]
            if cands:
                trigger = cands[0]
                self._trigger_times = [t for t in self._trigger_times if t > trigger]
        return {"trigger": trigger, "announced": announced, "breakdown": None,
                "camera": round(announced - trigger, 3) if trigger and announced else None,
                "waited": round(t_start - announced, 3) if announced else None,
                "transfer": round(t_end - t_start, 3), "busy": 0.0,
                "method": "camera memory", "bytes": len(data)}

    def _display_name(self, folder: str, name: str) -> str:
        """The file name used on the computer. Card files keep the camera's own
        name. Shots sent straight to the computer arrive as capt0000.jpg,
        capt0001.nef... (library names, no pairing): each JPEG + RAW of one shot
        gets one shared name, CT_0001.JPG / CT_0001.NEF."""
        if folder != "/" or not name.lower().startswith("capt"):
            return name
        key = (folder, name)
        known = self._sdram_names.get(key)
        if known:
            return known
        ext = os.path.splitext(name)[1].upper()
        now = time.time()
        self._sdram_open = [s for s in self._sdram_open if now - s["t"] < 3.0]
        slot = next((s for s in self._sdram_open if ext not in s["exts"]), None)
        if slot is None:
            self._sdram_counter += 1
            slot = {"base": f"{getattr(config, 'MEMORY_PREFIX', 'CT')}_{self._sdram_counter:04d}", "exts": set(), "t": now}
            self._sdram_open.append(slot)
        slot["exts"].add(ext)
        slot["t"] = now
        self._sdram_names[key] = slot["base"] + ext
        if len(self._sdram_names) > 500:
            self._sdram_names = dict(list(self._sdram_names.items())[-200:])
        return slot["base"] + ext

    def _base_of(self, folder: str, name: str) -> str:
        return os.path.splitext(self._display_name(folder, name))[0]

    def _promote_raw_candidates(self, cam: gp.Camera, force: bool = False):
        """RAWs that came without a JPEG: show them from the JPEG the camera
        embeds in the RAW (raw_preview). Downloaded right away, like a JPEG."""
        if not self._raw_candidates:
            return
        grace = float(getattr(config, "RAW_ONLY_GRACE_SEC", 0.35))
        now = time.time()
        promoted = 0
        for key, t in list(self._raw_candidates.items()):
            if not (force or self._raw_only_mode or now - t >= grace):
                continue
            del self._raw_candidates[key]
            base = self._base_of(*key)
            owner = self.registry.get_or_create(base)
            if owner.jpeg_path or owner.jpeg_pending:
                self._queue_raw_normally([key])  # its JPEG turned up after all
                continue
            if not force:
                self._raw_only_mode = True
            owner.jpeg_pending = True
            if owner.dest_dir is None:
                owner.dest_dir = self._dest_dir_provider()
            self._pending_jpeg_owner[key] = owner
            self._pending_jpeg.append(key)
            self._raw_primary.add(key)
            promoted += 1
        if promoted:
            log.info("new: %d RAW file(s) with no JPEG -- showing the camera's JPEG from inside the RAW", promoted)
            self._download_pending_jpegs(cam, force=True)

    def _queue_rated_raws(self, why: str, captures=None):
        """COPY RATED RAWS: put the card RAW of every rated shot that isn't on the
        computer yet at the front of the RAW copy queue -- in any SAVE TO mode.
        Only those: unrated RAWs stay on the card. Copies run straight away (a
        shutter click still goes first, and each RAW is copied whole)."""
        caps = captures if captures is not None else self.registry.all_captures_newest_first()
        wanted = []
        for c in sorted(caps, key=lambda c: c.captured_at):
            if c.rating <= 0 or c.raw_path is not None or c.card_raw is None:
                continue
            key = tuple(c.card_raw)
            if key in self._rated_copy:
                continue
            wanted.append((key, c))
        if not wanted:
            if why == "COPY RATED RAWS pressed":
                self._emit({"type": "rated_copy", "state": "none"})
            return 0
        keys = [k for k, _ in wanted]
        rest = [k for k in self._pending_raw if k not in keys]
        for key, c in wanted:
            c.raw_pending = True
            self._pending_raw_owner[key] = c
            self._rated_copy.add(key)
            self._retry.pop(key, None)
            self._given_up.pop(key, None)
        self._pending_raw = keys + rest  # rated ones first
        log.info("COPY RATED RAWS (%s): %d RAW file(s) queued: %s", why, len(keys), [n for _, n in keys])
        self._emit({"type": "rated_copy", "state": "started", "count": len(keys), "why": why})
        self._emit({"type": "gallery", "captures": [c.to_dict() for c in self.registry.all_captures_newest_first()]})
        self._emit_raw_queue()
        return len(keys)

    def _queue_raw_normally(self, raw_files):
        """A RAW that has (or will have) its own JPEG: copied once shooting
        pauses, or left on the card (SAVE TO: CARD)."""
        if not raw_files:
            return
        if not self.copy_raw:
            log.info("new: SAVE TO CARD -- leaving %d RAW file(s) on the card: %s",
                     len(raw_files), [n for _, n in raw_files])
            return
        for folder, name in sorted(raw_files, key=lambda f: f[1]):
            if (folder, name) in self._pending_raw:
                continue
            owner = self.registry.get_or_create(self._base_of(folder, name))
            owner.raw_pending = True
            self._pending_raw.append((folder, name))
            self._pending_raw_owner[(folder, name)] = owner
        log.info("new: queued %d RAW file(s) for deferred transfer: %s",
                 len(raw_files), [n for _, n in raw_files])
        self._emit_raw_queue()

    def _app_burst_active(self) -> bool:
        """Optional (config.JPEG_DEFER_AFTER_APP_SHOT_SEC > 0, off since 4.7):
        hold JPEG downloads while app clicks keep coming. Off by default because
        it made app shooting arrive in big dumps; clicks are now fired between
        the pieces of a download instead (see _read_file)."""
        hold = float(getattr(config, "JPEG_DEFER_AFTER_APP_SHOT_SEC", 0.0) or 0.0)
        if hold <= 0:
            return False
        return self._has_pending_captures() or (time.time() - self._last_app_trigger_at) < hold

    def _download_pending_jpegs(self, cam: gp.Camera, force: bool = False):
        """Download queued JPEGs, oldest first, handing each one to the preview
        pipeline the moment it is off the card -- so shots reach the window one
        at a time, never as a batch. App clicks are fired in between (and in
        the middle of a download, between two pieces)."""
        if not self._pending_jpeg or getattr(self, "_downloading_jpegs", False):
            return  # (already inside this loop: it picks up the new ones itself)
        if not force and self._app_burst_active():
            return
        self._downloading_jpegs = True
        try:
            while self._pending_jpeg:
                self._checkpoint(cam)
                folder, name = self._pending_jpeg.pop(0)
                owner = self._pending_jpeg_owner.pop((folder, name), None)
                announced = self._announced_at.pop((folder, name), None)
                self._busy_sec = 0.0
                t_start = time.time()
                result = self._fetch_from_camera(cam, folder, name)
                if result is None:
                    kind = "rawprimary" if (folder, name) in self._raw_primary else "jpeg"
                    self._raw_primary.discard((folder, name))
                    if self._cam is None and self._mode == "events":
                        # camera went away mid-download: keep it for after reconnect
                        self._pending_jpeg.insert(0, (folder, name))
                        self._pending_jpeg_owner[(folder, name)] = owner
                        if kind == "rawprimary":
                            self._raw_primary.add((folder, name))
                        break
                    self._schedule_retry(cam, (folder, name), kind, owner)
                    continue
                if result is not None:
                    fname, data, preview_bytes, t_detected = result
                    t_end = time.time()
                    trigger = None
                    if announced is not None:
                        # an app click shortly before this shot was announced = its shutter time
                        cands = [t for t in self._trigger_times if 0 <= announced - t < 5.0]
                        if cands:
                            trigger = cands[0]
                            self._trigger_times = [t for t in self._trigger_times if t > trigger]
                    breakdown = None
                    if trigger is not None and announced is not None:
                        acc = self._trigger_accepted.get(trigger)
                        evs = self._events_between(trigger, announced)
                        done = next((e["t"] for e in evs if e["what"].startswith("capture complete")), None)
                        breakdown = {"accepted": round(acc[0] - trigger, 3) if acc else None,
                                     "busyRetries": acc[1] if acc else 0,
                                     "method": ("ABC"[acc[2]] if acc and 0 <= acc[2] < 3 else "libgphoto2")
                                               if acc else None,
                                     "captureComplete": done, "events": evs[:12]}
                    elif announced is not None:
                        # camera shutter: what the camera reported in the 5 s before the file
                        start = max(announced - 5.0, getattr(self, "_prev_jpeg_announced", 0.0) + 0.001)
                        evs = [{"t": round(t - announced, 3), "what": w}
                               for t, w in self._event_trace if start <= t <= announced]
                        done = [e for e in evs if e["what"].startswith("capture complete")]
                        breakdown = {"accepted": None, "busyRetries": 0,
                                     "captureToFile": round(-done[-1]["t"], 3) if done else None,
                                     "events": evs[-12:]}
                    if announced is not None:
                        self._prev_jpeg_announced = announced
                    timing = {
                        "trigger": trigger, "announced": announced, "breakdown": breakdown,
                        "camera": round(announced - trigger, 3) if trigger and announced else None,
                        "waited": round(t_start - announced, 3) if announced else None,
                        "transfer": round(t_end - t_start, 3),
                        "busy": round(self._busy_sec, 3),
                        "method": self._last_read_method,
                        "bytes": len(data),
                    }
                    self._submit_for_preview(fname, data, t_detected, preview_bytes, owner,
                                             stream=self._last_stream, timing=timing,
                                             raw_primary=(folder, name) in self._raw_primary)
                self._raw_primary.discard((folder, name))
                if not self.connected or self._cam is None and self._mode == "events":
                    break
        finally:
            self._downloading_jpegs = False

    # ---------------------------------------------------------------- ordered preview pipeline

    def _submit_for_preview(self, name, data, t_detected, preview_bytes, owner, stream=None, timing=None,
                            raw_primary=False):
        with self._order_lock:
            seq = self._next_seq
            self._next_seq += 1
        fut = self._preview_executor.submit(self._save_and_show, seq, name, data, t_detected,
                                            preview_bytes, owner, stream, timing, raw_primary)
        fut.add_done_callback(self._log_future_error)

    def _save_and_show(self, seq, name, data, t_detected, preview_bytes, owner, stream=None, timing=None,
                       raw_primary=False):
        out: list[dict] = []
        try:
            if raw_primary:
                self._save_raw_primary(name, data, t_detected, owner, out, timing)
            else:
                self._save_and_register(name, data, t_detected, preview_bytes, owner, out=out, stream=stream,
                                        timing=timing)
        except Exception:
            log.error("saving %s failed:\n%s", name, traceback.format_exc())
            out.append({"type": "error", "message": f"{name} could not be saved or shown."})
        finally:
            self._emit_in_order(seq, out)

    def _emit_in_order(self, seq: int, events: list[dict]):
        """Send a shot's window events only after every earlier shot's events,
        so the filmstrip and the view always move forward."""
        with self._order_lock:
            self._ready_events[seq] = events
            while self._emit_seq in self._ready_events:
                for ev in self._ready_events.pop(self._emit_seq):
                    self._emit(ev)
                self._emit_seq += 1

    # ---------------------------------------------------------------- file discovery (events)

    def _clear_macos_camera_helpers(self):
        """macOS's Image Capture helper (ptpcamerad / PTPCamera) grabs any camera
        that is plugged in, which locks libgphoto2 out. Clear it right before we
        try to connect -- and ONLY then. Once our session holds the camera the
        helper can't take it, and killing it over and over just makes macOS
        relaunch it, with each new copy reaching for the camera; that kept the
        camera's own Play button and menus locked (see launcher.c)."""
        if sys.platform != "darwin" or not getattr(config, "CLEAR_MACOS_CAMERA_HELPER", True):
            return
        try:
            subprocess.run(["/usr/bin/killall", "-q", "PTPCamera", "ptpcamerad", "Image Capture Extension"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _attempt_connect_events(self):
        """Open the ONE persistent session. No baseline listing: files already on
        the card are never announced, so connect is instant."""
        self._clear_macos_camera_helpers()
        try:
            cam = gp.Camera()
            cam.init()
        except gp.GPhoto2Error as e:
            log.debug("Connect probe failed (expected while camera is unplugged): %s", e)
            return

        ok = False
        dest_ok, dest_detail = True, ""
        self._pc_held = False  # fresh session: camera mode is whatever it is now
        self._pc_for_sdram = False
        self._opcode_widget = None
        try:
            self.model = self._read_model(cam)
            self.last_battery = self._read_battery(cam)
            # The key step -- see _release_control_mode docstring.
            self._release_control_mode(cam)
            self._ensure_capture_target_card(cam)
            self._apply_image_review(cam)
            self.settings_snapshot = self._read_settings_snapshot(cam)
            dest_ok, dest_detail = self._apply_destination(cam)
            self._prime_card_index(cam)
            if not self._journal_loaded:
                self._journal_loaded = True
                self._recover_from_journal(cam)
            self._retry_given_up("camera connected")
            now = time.time()
            self._last_release_at = now
            self._last_integrity_at = now
            self._last_file_event_at = 0.0
            self._free_baseline = self._get_total_free_kbytes(cam)
            self._free_drop_at = None
            self._cam = cam
            self.connected = True
            ok = True
        except Exception:
            log.error("Unexpected error during connect:\n%s", traceback.format_exc())
        finally:
            if not ok:
                self._safe_exit(cam)
                self._cam = None
                self.connected = False

        if self.connected:
            log.info("events mode: persistent session open (no baseline listing)")
            self._emit({
                "type": "camera_status",
                "status": "READY",
                "model": self.model,
                "battery": self.last_battery,
            })
            self._emit({"type": "camera_settings", "settings": self.settings_snapshot})
            self._emit_lcd_review()
            self._emit_destination(dest_ok, dest_detail)
            self._emit_transfer_status()
            self._emit_health(cam)

    def _prime_card_index(self, cam: gp.Camera):
        """Read the folder new photos go into (the newest DCIM folder on each
        card) once, at connect. The camera library insists on reading every
        file's details in that folder the first time a new photo lands there;
        doing it now means the first shot isn't held up by it."""
        if not getattr(config, "PRIME_CARD_INDEX_AT_CONNECT", True):
            return
        self._emit({"type": "camera_status", "status": "PREPARING", "model": self.model})
        t0 = time.time()
        total = 0
        try:
            storages = [n for n, _ in cam.folder_list_folders("/")]
        except gp.GPhoto2Error as e:
            log.info("card index: could not list cards (%s)", e)
            return
        for st in storages:
            dcim = f"/{st}/DCIM"
            try:
                subs = sorted(n for n, _ in cam.folder_list_folders(dcim))
            except gp.GPhoto2Error:
                continue
            if not subs:
                continue
            folder = f"{dcim}/{subs[-1]}"
            try:
                n = len(list(cam.folder_list_files(folder)))
                total += n
                log.info("card index: %s has %d file(s)", folder, n)
            except gp.GPhoto2Error as e:
                log.info("card index: could not read %s (%s)", folder, e)
        log.info("card index: read %d existing file(s) in %.2fs -- first shot won't wait for it",
                 total, time.time() - t0)

    def _events_disconnected(self, reason: str):
        log.info("events mode: %s -- treating as disconnect", reason)
        self._safe_exit(self._cam)
        self._cam = None
        self._mark_disconnected()

    def _events_step(self):
        """One turn of the events-mode loop: run a queued command if there is one,
        otherwise wait (briefly) for camera events."""
        try:
            cmd = self._cmd_queue.get_nowait()
        except queue.Empty:
            cmd = None
        if cmd is not None:
            if cmd["type"] == "_shutdown":
                self._running = False
                return
            self._handle_command(cmd)
            return
        test = self._screen_test
        if test is not None:
            if time.time() >= test["until"]:
                self._end_screen_test()
            elif test["mode"] == "slow" and self._cam is not None:
                self._poll_events(poll_ms=20, housekeeping=False)
                self._wait_for_command_or_timeout(1.0)
            else:  # "silent" (session open, zero USB traffic) or "closed"
                self._wait_for_command_or_timeout(0.3)
            return
        if self._lv_on and self._cam is not None:
            self._lv_step(self._cam)
            if self._cam is not None:
                self._poll_events(poll_ms=int(getattr(config, "LIVEVIEW_EVENT_POLL_MS", 1)))
            return
        if self.listen_interval > 0:
            self._poll_events(poll_ms=20)
            if self._running and self.connected and not self._has_pending_captures():
                self._wait_for_command_or_timeout(self.listen_interval)
            return
        self._poll_events()

    # ---------------------------------------------------------------- camera screen test

    def _start_screen_test(self, mode: str, seconds: float):
        """Diagnostic: change how much the app talks to the camera for a short
        time, so the photographer can see which level lets the camera's own
        screen (review / Play) work. Modes: "slow" = ask for new shots once a
        second only; "silent" = no USB traffic at all, connection kept open;
        "closed" = connection closed (shots taken now won't come in by
        themselves -- they stay on the card)."""
        if self._screen_test is not None:
            self._end_screen_test()
        if not self.connected or self._cam is None:
            self._emit({"type": "error", "message": "Connect the camera before running the screen test."})
            self._emit({"type": "screen_test", "active": False, "mode": mode})
            return
        if mode == "closed":
            self._safe_exit(self._cam)
            self._cam = None
        self._screen_test = {"mode": mode, "until": time.time() + max(5.0, min(seconds, 120.0))}
        log.info("SCREEN TEST: step '%s' for %.0fs", mode, seconds)
        self._emit({"type": "screen_test", "active": True, "mode": mode, "seconds": seconds})

    def _end_screen_test(self):
        test, self._screen_test = self._screen_test, None
        if test is None:
            return
        log.info("SCREEN TEST: step '%s' finished", test["mode"])
        if test["mode"] == "closed" or self._cam is None:
            self._cam = None
            self.connected = False
            self._attempt_connect_events()
            if not self.connected:
                self._mark_disconnected()
        self._emit({"type": "screen_test", "active": False, "mode": test["mode"]})

    def _collect_events(self, cam: gp.Camera, timeout_ms: int):
        """Read camera announcements. Returns the (folder, name) of new files, or
        None if the camera went away. After the first new file it keeps listening
        only briefly (a JPEG and its RAW are announced together) and never longer
        than EVENT_DRAIN_MAX_MS: 4.6 kept listening as long as the camera kept
        talking, which during fast shooting let several shots pile up and then
        arrive all at once."""
        drain_ms = int(getattr(config, "EVENT_DRAIN_MS", 40))
        drain_max = float(getattr(config, "EVENT_DRAIN_MAX_MS", 150)) / 1000.0
        timeout_code = getattr(gp, "GP_ERROR_TIMEOUT", -10)
        evt_file_added = getattr(gp, "GP_EVENT_FILE_ADDED", 2)
        evt_timeout = getattr(gp, "GP_EVENT_TIMEOUT", 1)
        new_files: list[tuple[str, str]] = []
        timeout = timeout_ms
        first_file_at = None
        got_jpeg = False
        while True:
            try:
                res = cam.wait_for_event(timeout)
            except gp.GPhoto2Error as e:
                if getattr(e, "code", None) == timeout_code:
                    break
                res = self._event_error_survived(cam, e)
                if res is None:
                    self._events_disconnected(f"wait_for_event failed: {e}")
                    return None
                # (res is the camera's next event -- it may be a new file: handle it below)
            ev_type, ev_data = res[-2], res[-1]
            if ev_type == evt_timeout:
                break
            if ev_type != evt_file_added:
                self._trace_event(ev_type, ev_data)
            if ev_type == evt_file_added:
                try:
                    folder, name = ev_data.folder, ev_data.name
                    if isinstance(folder, bytes):
                        folder = folder.decode("utf-8", "replace")
                    if isinstance(name, bytes):
                        name = name.decode("utf-8", "replace")
                    if folder == "/":
                        self._grab_mem(cam, (folder, name))  # before the next wait_for_event evicts it
                    new_files.append((folder, name))
                    self._announced_at[(folder, name)] = time.time()
                    if first_file_at is None:
                        first_file_at = time.time()
                    if os.path.splitext(name)[1].lower() not in RAW_EXTENSIONS:
                        got_jpeg = True
                except AttributeError:
                    log.warning("events: FILE_ADDED without folder/name: %r", ev_data)
            # Something arrived: keep reading until the queue is quiet, but never
            # hold up a shutter click or a finished shot. Once a JPEG is in hand,
            # only pick up what is already waiting (its RAW) and go download it.
            timeout = 5 if got_jpeg else drain_ms
            if self._has_pending_captures():
                break
            if first_file_at is not None and time.time() - first_file_at >= drain_max:
                break
        return new_files

    def _event_error_survived(self, cam: gp.Camera, err):
        """A wait_for_event() error is not always a lost connection: libgphoto2
        also downloads camera-memory images inside it, and a failed download
        surfaces here. If the camera answers straight away, carry on. Returns
        that answer (an event, which may be a new file) or None = disconnected."""
        try:
            res = cam.wait_for_event(10)
        except gp.GPhoto2Error as e2:
            if getattr(e2, "code", None) != getattr(gp, "GP_ERROR_TIMEOUT", -10):
                return None
            res = (getattr(gp, "GP_EVENT_TIMEOUT", 1), None)
        log.warning("events: wait_for_event failed (%s) but the camera still answers -- continuing", err)
        if self.destination == "computer":
            self._mem_stranded += 1
            log.warning("camera memory: a download from the camera's memory failed; that image stays in the "
                        "camera and should come through with the next shot (%d so far)", self._mem_stranded)
            self._emit({"type": "notice", "message": "A transfer from the camera's memory hiccupped; that shot "
                        "stays in the camera and comes through with your next shot."})
        return res

    _EVENT_NAMES = {0: "", 3: "folder added", 4: "capture complete", 5: "file changed"}

    def _trace_event(self, ev_type, ev_data):
        """Keep a short, timed list of the camera's other announcements."""
        try:
            what = self._EVENT_NAMES.get(int(ev_type), f"event {ev_type}")
            if ev_data is not None and not what:
                what = str(ev_data).strip()[:60]
            elif ev_data is not None and isinstance(ev_data, str) and ev_data.strip():
                what += ": " + ev_data.strip()[:40]
        except Exception:
            what = "?"
        now = time.time()
        self._event_trace.append((now, what or "unknown"))
        if len(self._event_trace) > 80:
            self._event_trace = self._event_trace[-60:]

    def _events_between(self, t0: float, t1: float) -> list[dict]:
        return [{"t": round(t - t0, 3), "what": w} for t, w in self._event_trace if t0 <= t <= t1]

    def _poll_events(self, poll_ms: int | None = None, housekeeping: bool = True):
        cam = self._cam
        if poll_ms is None:
            poll_ms = int(getattr(config, "EVENT_POLL_MS", 200))
        backlog, self._event_backlog = self._event_backlog, []
        t_wait = time.time()
        # Shots announced during a RAW copy are handled first, without waiting.
        collected = self._collect_events(cam, int(getattr(config, "EVENT_DRAIN_MS", 40)) if backlog else poll_ms)
        if collected is None:
            self._event_backlog = backlog + self._event_backlog  # still on the card
            return
        new_files = backlog + collected

        waited = time.time() - t_wait
        if waited > 1.5:
            log.info("events: wait_for_event blocked %.2fs (camera busy writing?)", waited)

        # Drop accidental duplicate announcements, but only within a short window:
        # after a card swap the camera may legitimately reuse a filename.
        now_ = time.time()
        self._recent_files = {k: v for k, v in self._recent_files.items() if now_ - v < 120}
        if len(self._announced_at) > 200:  # RAWs are never looked up: forget old ones
            self._announced_at = {k: v for k, v in self._announced_at.items() if now_ - v < 120}
        fresh = []
        for item in new_files:
            if item not in self._recent_files:
                self._recent_files[item] = now_
                fresh.append(item)
        if fresh:
            self._last_file_event_at = time.time()
            log.info("events: %d new file(s): %s", len(fresh), [n for _, n in fresh])
            self._process_new_files(cam, fresh)
        elif self._pending_jpeg and self._cam is not None:
            self._download_pending_jpegs(cam)
        if self._raw_candidates and self._cam is not None:
            self._promote_raw_candidates(cam)
        if self._retry and self._cam is not None:
            self._process_retries(cam)
        if (self._mem_queue or self._mem_hold is not None) and self._cam is not None:
            self._drain_memory(cam)
        if self._cam is None:
            return  # disconnected while downloading

        if housekeeping:
            self._events_housekeeping(cam, had_files=bool(fresh))

    def _check_raw_only(self):
        """(Retired in 4.8: RAW-only shots are now shown from the JPEG inside
        the RAW, so there is nothing to warn about.)"""
        self._skipped_raw.clear()
        if not self._skipped_raw:
            return
        now = time.time()
        for base, t in list(self._skipped_raw.items()):
            if now - t < 4.0:
                continue
            del self._skipped_raw[base]
            has_jpeg = any(c.base_name == base and (c.jpeg_path or c.jpeg_pending)
                           for c in self.registry.all_captures_newest_first())
            if not has_jpeg and not self._raw_only_warned:
                self._raw_only_warned = True
                log.warning("COPY RAW is off and %s came without a JPEG -- camera is saving RAW only", base)
                self._emit({"type": "error",
                            "message": "The camera is saving RAW only, and COPY RAW is off, so nothing is "
                                       "coming in. Turn COPY RAW on, or set the camera to RAW + JPEG."})

    def _events_housekeeping(self, cam: gp.Camera, had_files: bool):
        now = time.time()
        self._check_raw_only()
        interval = float(getattr(config, "CONTROLMODE_RELEASE_INTERVAL_SEC", 2.0))
        if self.lcd_review:
            # Leave the camera alone so its screen (review / Play) keeps working:
            # release only when an app-fired shot left it in PC mode, plus the
            # optional keep-alive (config.LCD_REVIEW_KEEPALIVE_SEC, off by default).
            keepalive = float(getattr(config, "LCD_REVIEW_KEEPALIVE_SEC", 0) or 0)
            due = self._pc_mode_suspected or (
                keepalive > 0 and not self._review_hold_active()
                and now - self._last_release_at >= keepalive)
        else:
            due = had_files or now - self._last_release_at >= interval
        if due and self._lv_on:
            due = False  # handing control back to the camera would end live view (done when it stops)
        if due:
            self._release_control_mode(cam, quiet=True)
            self._last_release_at = time.time()
        if had_files:
            return
        if self._pending_raw and self._raw_drain_allowed():
            self._drain_one_raw(cam)
            if not self.lcd_review:
                self._release_control_mode(cam, quiet=True)
                self._last_release_at = time.time()
            return
        integrity_every = float(getattr(config, "INTEGRITY_CHECK_INTERVAL_SEC", 5.0))
        if self.lcd_review:
            integrity_every = max(integrity_every, 30.0)
        if now - self._last_integrity_at >= integrity_every:
            self._integrity_check(cam)
        health_every = float(getattr(config, "HEALTH_CHECK_INTERVAL_SEC", 60.0))
        if not self._lv_on and now - self._last_health_at >= health_every:
            self._emit_health(cam)

    def _integrity_check(self, cam: gp.Camera):
        """Warning-only safety net for events mode: if the card's free space drops
        and no new-file event is announced within INTEGRITY_MISSED_SHOT_SEC, tell the
        photographer a shot may have been missed. Does NOT try to recover -- there is
        no cheap way to tell "missed" from "already on the card" without a listing."""
        now = time.time()
        prev = self._last_integrity_at
        self._last_integrity_at = now
        free = self._get_total_free_kbytes(cam)
        if free is None:
            return
        if self._free_baseline is None:
            self._free_baseline = free
            return

        if free < self._free_baseline - 1024:  # dropped by more than ~1 MB
            explained = self._last_file_event_at >= (prev - 2.0)
            if not explained and self._free_drop_at is None:
                self._free_drop_at = now
            self._free_baseline = free
        elif free > self._free_baseline + 1024:  # files deleted / card swapped: re-base
            self._free_baseline = free

        missed_after = float(getattr(config, "INTEGRITY_MISSED_SHOT_SEC", 30.0))
        if self._free_drop_at is not None and now - self._free_drop_at >= missed_after:
            if self._last_file_event_at < self._free_drop_at:
                log.warning("integrity: card free space dropped but no new-file event for %.0fs "
                            "-- a shot may have been missed", now - self._free_drop_at)
                self._emit({
                    "type": "error",
                    "message": "Card space dropped but no new photo was reported \u2014 a shot may "
                               "have been missed. Check the card.",
                })
            self._free_drop_at = None

    # ---------------------------------------------------------------- file discovery (polling)

    def _get_total_free_kbytes(self, cam: gp.Camera) -> int | None:
        """A single PTP GetStorageInfo call -- O(1) regardless of how many
        files are on the card, unlike folder_list_files which appears to
        cost one round-trip per file on this camera/driver (confirmed via
        logged timing: listing cost scales with file count, ~4s at 50
        files). Used as a cheap "did anything change" pre-check so most
        scans can skip the expensive listing entirely. Returns None if
        this isn't available, so callers can fall back to always listing.
        """
        try:
            storage_list = cam.get_storageinfo()
        except (gp.GPhoto2Error, AttributeError) as e:
            log.info("get_storageinfo unavailable, free-space pre-check disabled: %s", e)
            return None

        total_free = 0
        found_any = False
        for info in storage_list:
            try:
                total_free += info.freekbytes
                found_any = True
            except AttributeError:
                continue
        return total_free if found_any else None

    def _list_files_recursive(self, cam: gp.Camera, folder: str) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []

        files = cam.folder_list_files(folder)
        for i in range(files.count()):
            result.append((folder, files.get_name(i)))

        subfolders = cam.folder_list_folders(folder)
        for i in range(subfolders.count()):
            sub_name = subfolders.get_name(i)
            sub_path = (folder.rstrip("/") + "/" + sub_name) if folder != "/" else "/" + sub_name
            result.extend(self._list_files_recursive(cam, sub_path))

        return result

    def _release_after_scan(self, cam: gp.Camera):
        """Polling mode: release after each scan -- unless the camera-screen
        switch is on and nothing put the camera in PC mode (see config)."""
        if self.lcd_review and not self._pc_mode_suspected:
            return
        self._release_control_mode(cam)

    def _checkpoint(self, cam: gp.Camera):
        """Fire any app shutter clicks that arrived while a scan is running,
        on the session that scan already has open -- no waiting for the scan
        to finish and no second session init. Called at every safe point."""
        if self._has_pending_captures():
            self._fire_pending_captures(cam)
        if self._lv_running and self._lv_on and not self._lv_in_step:
            self._lv_step(cam)  # keep live view moving between pieces of a download

    def _raw_drain_allowed(self) -> bool:
        """RAW copies (~50 MB each) are deferred until you pause shooting:
        no new file and no shutter click for config.RAW_DEFER_IDLE_SEC, and
        nothing else waiting for the camera. The files stay safely on the
        card meanwhile. Set RAW_DEFER_IDLE_SEC = 0 to copy them immediately
        (the old behavior)."""
        idle_needed = getattr(config, "RAW_DEFER_IDLE_SEC", 3.0)
        if self.lcd_review:
            idle_needed = max(idle_needed, float(getattr(config, "LCD_REVIEW_HOLD_SEC", 8.0)))
        if self.destination == "computer":
            idle_needed = 0.3  # nothing on the card: empty the camera's memory promptly
        if self._pending_raw and self._pending_raw[0] in self._rated_copy:
            idle_needed = 0.3  # COPY RATED RAWS was pressed: copy now (shutter clicks still go first)
        if idle_needed <= 0:
            return True
        if self._has_pending_captures() or not self._cmd_queue.empty() or self._pending_jpeg:
            return False
        return (time.time() - self._last_shot_activity) >= idle_needed

    def _drain_one_raw(self, cam: gp.Camera, pausable: bool = True):
        """Copy the oldest queued RAW. If a new shot is announced (or a click or
        a settings change comes in) part-way, the copy steps aside and carries
        on from the same point later -- a big RAW never sits between you and
        your next picture."""
        folder, name = self._pending_raw[0]
        t_raw = time.time()
        result = self._fetch_from_camera(cam, folder, name, pausable=pausable)
        if result is _PAUSED:
            buf, done = self._raw_partial.get((folder, name), (b"", 0))
            log.info("RAW copy of %s paused at %d%% for a new shot / command (%.2fs so far)",
                     name, 100 * done // max(1, len(buf)), time.time() - t_raw)
            return
        if result is None and self._cam is None and self._mode == "events":
            log.info("RAW copy of %s interrupted by a disconnect -- it stays queued", name)
            return
        if self._pending_raw and self._pending_raw[0] == (folder, name):
            self._pending_raw.pop(0)
        owner = self._pending_raw_owner.pop((folder, name), None)
        if result is None:
            self._schedule_retry(cam, (folder, name), "raw", owner)
        if result is not None:
            raw_name, raw_data, _preview_bytes, raw_t_detected = result
            self._save_and_register(raw_name, raw_data, t_detected=raw_t_detected, capture=owner)
        if (folder, name) in self._rated_copy:
            self._rated_copy.discard((folder, name))
            if result is not None:
                self._rated_copy_done += 1
            if not self._rated_copy:
                n_done, self._rated_copy_done = self._rated_copy_done, 0
                log.info("COPY RATED RAWS: finished (%d copied)", n_done)
                self._emit({"type": "rated_copy", "state": "done", "copied": n_done})
        log.info("scan: deferred RAW transfer of %s took %.2fs (%d still queued)",
                  name, time.time() - t_raw, len(self._pending_raw))
        self._emit_raw_queue()

    @staticmethod
    def _log_future_error(fut):
        exc = fut.exception()
        if exc is not None:
            log.error("Background save/preview task failed: %r", exc)

    def _scan_for_new_files(self) -> bool:
        """Idle tick: open a fresh short session, list files, download
        anything new, close the session immediately. Runs regardless of
        whether an app "capture" command was just issued -- that's what
        makes the physical shutter button work. Returns True if any new
        file was found/downloaded this call.

        Speed notes (see also _fire_pending_captures / _raw_drain_allowed):
          * App shutter clicks are fired at checkpoints INSIDE the scan, on
            the already-open session, instead of waiting for it to end.
          * JPEGs are downloaded immediately (needed for the preview); RAWs
            are only copied once you pause shooting.
          * Save + preview generation run in the background pool and this
            scan does NOT wait for them, so the camera thread is free again
            (and a shutter click can go through) while previews render.
          * The cheap free-space pre-check now applies even while RAWs are
            queued, so a backlog no longer forces a full listing every tick.

        Listing cost, mitigations and why session-per-operation is REQUIRED
        are unchanged: folder_list_files costs one PTP round-trip per file
        (~76 ms each), so most scans skip it via the free-space check, and a
        persistent session breaks detection (stale libgphoto2 cache) -- see
        _attempt_connect's docstring.
        """
        FULL_RESCAN_EVERY = 20
        t0 = time.time()
        try:
            cam = gp.Camera()
            cam.init()
        except gp.GPhoto2Error as e:
            log.info("Camera no longer reachable during scan (disconnect?): %s", e)
            self._mark_disconnected()
            return False

        # Free space is read BEFORE any shutter click is fired below, so a shot
        # fired here always shows up as a free-space change on the next scan.
        free_kb = self._get_total_free_kbytes(cam)
        self._checkpoint(cam)

        due_for_full = self._active_folder is None or self._scans_since_full_rescan >= FULL_RESCAN_EVERY
        if (free_kb is not None and self._last_free_kbytes is not None
                and free_kb == self._last_free_kbytes and not due_for_full):
            log.info("scan: free space unchanged (%d KB, %.2fs) -- skipped listing", free_kb, time.time() - t0)
            if self._pending_raw and self._raw_drain_allowed():
                self._drain_one_raw(cam)
            self._release_after_scan(cam)
            self._safe_exit(cam)
            return False
        self._last_free_kbytes = free_kb

        do_full = due_for_full
        try:
            if do_full:
                current_set = set(self._list_files_recursive(cam, "/"))
                self._scans_since_full_rescan = 0
                folders_with_files = {folder for folder, _ in current_set}
                if folders_with_files:
                    self._active_folder = sorted(folders_with_files)[0]
                new_files = current_set - self._known_files
                self._known_files = current_set
            else:
                files = cam.folder_list_files(self._active_folder)
                current_for_folder = {(self._active_folder, files.get_name(i)) for i in range(files.count())}
                self._scans_since_full_rescan += 1
                known_for_folder = {(f, n) for f, n in self._known_files if f == self._active_folder}
                new_files = current_for_folder - known_for_folder
                self._known_files = (self._known_files - known_for_folder) | current_for_folder
            log.info("scan: init+list took %.2fs, %d known (full=%s)",
                      time.time() - t0, len(self._known_files), do_full)
        except gp.GPhoto2Error as e:
            log.warning("Scan listing failed: %s", e)
            self._safe_exit(cam)
            return False
        except Exception:
            log.error("Unexpected error during scan:\n%s", traceback.format_exc())
            self._safe_exit(cam)
            return False

        self._checkpoint(cam)

        if new_files:
            self._process_new_files(cam, new_files)

        if self._pending_raw and self._raw_drain_allowed():
            self._checkpoint(cam)
            self._drain_one_raw(cam)

        self._release_after_scan(cam)
        self._safe_exit(cam)
        log.info("scan: total %.2fs", time.time() - t0)
        return bool(new_files)

    # ---------------------------------------------------------------- command dispatch

    # ---------------------------------------------------------------- gallery commands (own thread pool, no camera contention)

    def submit_gallery_command(self, cmd: dict):
        """Entry point for get_gallery/set_rating/get_thumbnail/
        get_full_preview -- called directly from ws_server (NOT via
        self.submit/_cmd_queue), since none of these touch the camera at
        all and shouldn't have to wait behind a scan or capture that's
        currently in progress on the camera thread."""
        self._gallery_executor.submit(self._handle_gallery_command, cmd)

    def _handle_gallery_command(self, cmd: dict):
        try:
            if cmd["type"] == "get_gallery":
                self._emit({
                    "type": "gallery",
                    "captures": [c.to_dict() for c in self.registry.all_captures_newest_first()],
                })
            elif cmd["type"] == "set_rating":
                cap = self.registry.get_by_id(cmd["captureId"])
                if cap is None:
                    self._emit({"type": "error", "message": "Unknown capture."})
                else:
                    cap.rating = max(0, min(4, int(cmd["rating"])))
                    # Normally the rating goes with the RAW. With COPY RAW off there's
                    # no RAW here, so it goes into the JPEG (and a DSC_xxxx.xmp next to
                    # it, which also applies to the RAW if it's copied in later).
                    target = cap.raw_path or (cap.jpeg_path if not self.copy_raw and not cap.raw_pending
                                              and not cap.preview_from_raw else None)
                    if target:
                        try:
                            file_manager.write_rating_xmp(Path(target), cap.rating)
                        except OSError as e:
                            log.warning("Failed to write rating XMP for %s: %s", target, e)
                    self._emit({
                        "type": "rating_changed",
                        "captureId": cap.capture_id,
                        "rating": cap.rating,
                    })
            elif cmd["type"] == "new_session":
                self._start_new_session()
            elif cmd["type"] == "get_session":
                self._emit({"type": "app_info", "version": getattr(config, "APP_VERSION", "")})
                self._emit_session()
                self._emit_raw_queue()
                self._emit_lcd_review()
                self._emit({"type": "copy_raw", "enabled": self.copy_raw})
                self._emit_destination()
            elif cmd["type"] == "get_thumbnail":
                self._send_image_for_capture(cmd["captureId"], max_dimension=320, quality=75,
                                              event_type="thumbnail")
            elif cmd["type"] == "get_full_preview":
                try:
                    req_dim = int(cmd.get("maxDimension") or 2000)
                except (TypeError, ValueError):
                    req_dim = 2000
                req_dim = max(2000, min(req_dim, 10000))
                self._send_image_for_capture(cmd["captureId"], max_dimension=req_dim,
                                              quality=88 if req_dim <= 2000 else 92,
                                              event_type="preview_ready_from_gallery")
        except Exception:
            log.error("Unexpected error handling gallery command %r:\n%s", cmd, traceback.format_exc())
            self._emit({
                "type": "error",
                "message": "Unexpected error handling gallery request.",
            })

    def _session_for_command(self):
        """Session to run a settings command on: the persistent one in events mode,
        or a fresh short one in polling mode. Returns None (after reporting the
        disconnect) if the camera can't be reached."""
        if self._mode == "events":
            return self._cam
        try:
            cam = gp.Camera()
            cam.init()
            return cam
        except gp.GPhoto2Error as e:
            self._emit({"type": "error", "message": "Camera disconnected.", "detail": str(e)})
            self._mark_disconnected()
            return None

    def _end_command_session(self, cam: gp.Camera):
        if self._mode != "events":
            self._safe_exit(cam)

    def _handle_command(self, cmd: dict):
        try:
            if cmd["type"] == "capture":
                self._do_capture()
            elif cmd["type"] == "get_status":
                self._emit({
                    "type": "camera_status",
                    "status": "READY" if self.connected else "DISCONNECTED",
                    "model": self.model,
                    "battery": self.last_battery,
                })
            elif cmd["type"] == "_wake":
                pass  # only exists to interrupt the idle wait -- see submit()
            elif cmd["type"] == "liveview":
                self._lv_set(bool(cmd.get("on")))
            elif cmd["type"] == "liveview_af":
                self._lv_autofocus()
            elif cmd["type"] == "liveview_afpoint":
                self._lv_move_af(float(cmd.get("fx", 0.5)), float(cmd.get("fy", 0.5)), bool(cmd.get("af")))
            elif cmd["type"] == "liveview_zoom":
                self._lv_set_zoom(str(cmd.get("value", "")))
            elif cmd["type"] == "copy_rated_raws":
                self._queue_rated_raws("COPY RATED RAWS pressed")
            elif cmd["type"] == "_queue_rated":  # (new session: the shots it just cleared)
                self._queue_rated_raws("new session", captures=cmd.get("captures"))
            elif cmd["type"] == "retry_failed":
                self._retry_given_up("RETRY pressed")
                if self.connected and self._cam is not None:
                    self._process_retries(self._cam)
            elif cmd["type"] in ("set_destination", "set_copy_raw"):
                if cmd["type"] == "set_copy_raw":  # 4.7 windows
                    mode = "both" if cmd.get("enabled", True) else "card"
                else:
                    mode = str(cmd.get("mode", "both")).lower()
                self._set_destination(mode if mode in ("card", "both", "computer") else "both")
            elif cmd["type"] == "set_trigger_variant":
                # "App shutter method" (4.7.5 speed test): which command fires the shutter.
                v = int(cmd.get("variant", 0) or 0)
                if 0 <= v < len(self._DIRECT_TRIGGERS):
                    self._direct_trigger_variant = v
                    self._direct_trigger_unavailable = False
                    self._trigger_variant_chosen = v != 0
                    log.info("app shutter method: %s (%s)", "ABC"[v], self._DIRECT_TRIGGERS[v])
                self._emit({"type": "trigger_variant", "variant": self._direct_trigger_variant})
            elif cmd["type"] in ("set_control_policy", "set_listen_interval", "set_lcd_review",
                                 "release_camera", "screen_test_start", "screen_test_stop"):
                log.info("ignoring retired command %s (v4.5: Capture One style only)", cmd["type"])
            elif cmd["type"] == "_retired_set_control_policy":
                pol = str(cmd.get("policy", "c1")).lower()
                if pol not in ("c1", "camera", "leave", "pc"):
                    pol = "c1"
                changed = pol != self.control_policy
                self.control_policy = pol
                self.lcd_review = pol != "camera"
                log.info("CAMERA LINK: %s", pol)
                self._emit_lcd_review()
                if changed and self.connected and self._mode == "events":
                    # Start from a fresh connection so the camera shows exactly
                    # what this mode does (libgphoto2 hands it back on exit).
                    self._events_disconnected(f"camera link changed to '{pol}' -- reconnecting")
            elif cmd["type"] == "set_lcd_review":
                self.lcd_review = bool(cmd.get("enabled", True))
                log.info("camera screen review: %s", "ON" if self.lcd_review else "OFF")
                if self.connected:
                    cam = self._session_for_command()
                    if cam is not None:
                        self._apply_image_review(cam)
                        self._end_command_session(cam)
                self._emit_lcd_review()
            elif cmd["type"] == "screen_test_start":
                self._start_screen_test(str(cmd.get("mode", "slow")), float(cmd.get("seconds", 30)))
            elif cmd["type"] == "screen_test_stop":
                self._end_screen_test()
            elif cmd["type"] == "set_listen_interval":
                self.listen_interval = max(0.0, min(5.0, float(cmd.get("seconds", 0) or 0)))
                log.info("event listening interval: %s", f"{self.listen_interval:.1f}s" if self.listen_interval else "continuous")
                self._emit({"type": "listen_interval", "seconds": self.listen_interval})
            elif cmd["type"] == "release_camera":
                if not self.connected:
                    self._emit({"type": "error", "message": "Camera disconnected."})
                else:
                    cam = self._session_for_command()
                    if cam is not None:
                        log.info("UNLOCK CAMERA pressed -- sending control-mode release")
                        self._release_control_mode(cam)
                        self._last_release_at = time.time()
                        self._end_command_session(cam)
                        self._emit({"type": "camera_released"})
            elif cmd["type"] == "set_preview_source":
                self.preview_source = cmd["source"]
                self._emit({"type": "preview_source_changed", "source": self.preview_source})
            elif cmd["type"] == "get_camera_settings":
                if not self.connected:
                    self._emit({"type": "error", "message": "Camera disconnected."})
                else:
                    cam = self._session_for_command()
                    if cam is None:
                        return
                    self.settings_snapshot = self._read_settings_snapshot(cam)
                    self._release_control_mode(cam, quiet=(self._mode == "events"))
                    self._end_command_session(cam)
                    self._emit({"type": "camera_settings", "settings": self.settings_snapshot})
            elif cmd["type"] == "bracket":
                self._do_bracket(cmd)
            elif cmd["type"] == "get_health":
                if self.connected and self._mode == "events" and self._cam is not None:
                    self._emit_health(self._cam)
            elif cmd["type"] == "get_all_camera_settings":
                if not self.connected:
                    self._emit({"type": "error", "message": "Camera disconnected."})
                else:
                    cam = self._session_for_command()
                    if cam is None:
                        return
                    try:
                        sections = self._read_all_settings(cam)
                    except gp.GPhoto2Error as e:
                        sections = []
                        self._emit({"type": "error", "message": "Couldn't read the camera's settings.",
                                    "detail": str(e)})
                    self._release_control_mode(cam, quiet=(self._mode == "events"))
                    self._end_command_session(cam)
                    self._emit({"type": "camera_settings_all", "sections": sections})
            elif cmd["type"] == "set_camera_setting" and cmd.get("name") in MANAGED_SETTINGS:
                self._emit({"type": "error",
                            "message": f"'{cmd.get('name')}' is controlled by the app itself (SAVE TO / live view)."})
            elif cmd["type"] == "set_camera_setting":
                if not self.connected:
                    self._emit({"type": "error", "message": "Camera disconnected."})
                else:
                    cam = self._session_for_command()
                    if cam is None:
                        return
                    self._set_one_setting(cam, cmd["name"], cmd["value"])
                    self._release_control_mode(cam, quiet=(self._mode == "events"))
                    self._end_command_session(cam)
            else:
                self._emit({"type": "error", "message": f"Unknown command: {cmd['type']}"})
        except Exception as e:  # noqa: BLE001 - last-resort guard so the worker never dies silently
            log.error("Unexpected error handling command %r:\n%s", cmd, traceback.format_exc())
            self._emit({
                "type": "error",
                "message": "Unexpected error in camera service.",
                "detail": f"{e}\n{traceback.format_exc()}",
            })

    # ---------------------------------------------------------------- capture (app-triggered)

    def _has_pending_captures(self) -> bool:
        return bool(self._pending_capture_times)

    def _take_pending_captures(self) -> list[float]:
        with self._capture_lock:
            taken = self._pending_capture_times
            self._pending_capture_times = []
        return taken

    def _discard_pending_captures(self, message: str):
        if self._take_pending_captures():
            self._emit({"type": "error", "message": message})

    def _pump_post_trigger(self, cam: gp.Camera):
        """Drain FILE_ADDED events right after trigger_capture(), before issuing any
        other command on this session. Required on Nikon bodies -- skipping this (or
        reading/writing a config value first) is what silently breaks app-triggered
        capture, even though the trigger call itself reports success."""
        deadline = time.time() + float(getattr(config, "POST_TRIGGER_PUMP_SEC", 4.0))
        timeout_code = getattr(gp, "GP_ERROR_TIMEOUT", -10)
        evt_file_added = getattr(gp, "GP_EVENT_FILE_ADDED", 2)
        evt_timeout = getattr(gp, "GP_EVENT_TIMEOUT", 1)
        found = []
        t0 = time.time()
        while time.time() < deadline:
            remaining_ms = max(50, int((deadline - time.time()) * 1000))
            try:
                ev_type, ev_data = cam.wait_for_event(min(remaining_ms, 1000))
            except gp.GPhoto2Error as e:
                if getattr(e, "code", None) == timeout_code:
                    break
                log.warning("post-trigger pump: wait_for_event failed: %s", e)
                break
            if ev_type == evt_timeout:
                break
            if ev_type == evt_file_added:
                try:
                    folder, name = ev_data.folder, ev_data.name
                    if isinstance(folder, bytes): folder = folder.decode("utf-8", "replace")
                    if isinstance(name, bytes): name = name.decode("utf-8", "replace")
                    if folder == "/":
                        self._grab_mem(cam, (folder, name))
                    found.append((folder, name))
                except AttributeError:
                    pass
                # A JPEG+RAW pair is the common case; stop as soon as we see 2 files
                # so we don't hold the session hostage waiting out the full timeout.
                if len(found) >= 2:
                    break
        log.info("post-trigger pump: %d file(s) in %.2fs%s", len(found), time.time() - t0,
                  "" if found else " (camera may still be writing -- idle poll will catch it)")
        if found:
            now_ = time.time()
            self._recent_files = {k: v for k, v in self._recent_files.items() if now_ - v < 120}
            fresh = [f for f in found if f not in self._recent_files]
            for f in fresh:
                self._recent_files[f] = now_
                self._known_files.add(f)
            if fresh:
                self._process_new_files(cam, fresh)

    def _fire_pending_captures(self, cam: gp.Camera) -> int:
        """Fire every queued app shutter click on an ALREADY-OPEN session.

        Fire-and-forget trigger_capture(): does NOT wait for or download the
        resulting file. The next scan tick picks it up, exactly like a
        physical shutter press (capturetarget is forced to the card at
        connect -- see _ensure_capture_target_card -- which is what makes
        that work).

        The shutter clicks never sit in _cmd_queue any more. submit() logs
        the click time; this runs at the top of the worker loop AND at
        checkpoints inside a running scan, so the click waits at most for
        the single camera call that is in flight. If the camera says it is
        busy (still finishing the previous shot) the trigger is retried.
        """
        clicks = self._take_pending_captures()
        fired = 0
        while clicks:
            t_click = clicks.pop(0)
            if not clicks:
                clicks.extend(self._take_pending_captures())  # clicked again meanwhile
            t_fire = time.time()
            self._emit({"type": "capture_started", "trigger": "app", "ts": t_fire})
            err = None
            direct = self.control_policy == "c1" and not self._direct_trigger_unavailable
            if direct:
                err = self._trigger_direct(cam)
                if err is not None and self._direct_trigger_unavailable:
                    direct = False  # fall back to libgphoto2's trigger below
            for _attempt in (range(TRIGGER_BUSY_RETRIES + 1) if not direct else ()):
                try:
                    cam.trigger_capture()
                    err = None
                    break
                except gp.GPhoto2Error as e:
                    err = e
                    if "busy" not in str(e).lower():
                        break
                    time.sleep(0.05)
            if err is None:
                fired += 1
                now_t = time.time()
                self._trigger_times = [t for t in self._trigger_times if now_t - t < 10] + [t_fire]
                self._trigger_accepted = {k: v for k, v in self._trigger_accepted.items() if now_t - k < 10}
                self._trigger_accepted[t_fire] = (now_t, getattr(self, "_last_trigger_busy", 0),
                                                  self._direct_trigger_variant if direct else -1)
                self._last_trigger_busy = 0
                self._last_shot_activity = time.time()
                self._last_app_trigger_at = time.time()
                if self._lv_on:
                    self._lv_recheck = True  # the shot interrupts live view; libgphoto2 restarts it
                log.info("app capture: click->trigger took %.2fs (trigger call itself %.2fs)",
                          time.time() - t_click, time.time() - t_fire)
                if not direct:
                    self._pc_mode_suspected = True  # libgphoto2 switched the camera to PC mode
                    # REQUIRED after libgphoto2's trigger_capture() on Nikon bodies: pump
                    # wait_for_event right away so its capture handshake completes.
                    self._pump_post_trigger(cam)
                # Direct trigger (Capture One style): nothing to wait for. The files are
                # announced by the camera and picked up by the normal event poll, so the
                # next click can fire immediately -- this is how Capture One shoots
                # several frames a second from the computer.
            else:
                log.error("app capture: trigger_capture() FAILED after %.2fs: %s", time.time() - t_click, err)
                self._emit({
                    "type": "error",
                    "message": "Unable to capture image.",
                    "detail": str(err),
                })
        return fired

    # ---------------------------------------------------------------- camera health

    def _read_storage(self, cam: gp.Camera) -> list[dict]:
        """Card capacity / free space / shots left, per card slot (PTP
        GetStorageInfo -- one cheap call)."""
        out = []
        try:
            infos = cam.get_storageinfo()
        except (gp.GPhoto2Error, AttributeError):
            return out
        for i, info in enumerate(infos):
            cap = getattr(info, "capacitykbytes", 0) or 0
            free = getattr(info, "freekbytes", None)
            images = getattr(info, "freeimages", None)
            fields = getattr(info, "fields", None)
            flag = getattr(gp, "GP_STORAGEINFO_FREESPACEIMAGES", None)
            if fields is not None and flag is not None and not (fields & flag):
                images = None           # the camera didn't fill in "shots left"
            label = (getattr(info, "description", "") or getattr(info, "label", "") or f"Card {i + 1}").strip()
            if free is None:
                continue
            out.append({"label": label, "capacityKB": int(cap), "freeKB": int(free),
                        "freeImages": int(images) if images is not None else None})
        return out

    def _emit_health(self, cam: gp.Camera):
        """Battery level and card space, so the window can warn before either
        runs out. Sent on connect and every HEALTH_CHECK_INTERVAL_SEC while idle."""
        self._last_health_at = time.time()
        battery = self._read_battery(cam)
        if battery is not None:
            self.last_battery = battery
        self._emit({"type": "camera_health", "battery": self.last_battery,
                    "storage": self._read_storage(cam)})

    # ---------------------------------------------------------------- bracketing

    def _set_quietly(self, cam: gp.Camera, name: str, value) -> bool:
        """Set one setting for bracketing: retried while the camera is busy
        (still exposing / writing), no error popups -- the bracket reports."""
        for _attempt in range(40):
            try:
                widget = cam.get_single_config(name)
                try:
                    widget.set_value(value)
                except TypeError:
                    widget.set_value(float(value))
                cam.set_single_config(name, widget)
                return True
            except gp.GPhoto2Error as e:
                if "busy" not in str(e).lower():
                    log.warning("bracket: setting %s=%s failed: %s", name, value, e)
                    return False
                time.sleep(0.1)
            except (TypeError, ValueError) as e:
                log.warning("bracket: %s=%s has the wrong type: %s", name, value, e)
                return False
        return False

    @staticmethod
    def _exposure_seconds(value: str) -> float:
        t = str(value).strip().rstrip("s").strip()
        try:
            if "/" in t:
                n, d = t.split("/", 1)
                return float(n) / float(d)
            return float(t)
        except (TypeError, ValueError, ZeroDivisionError):
            return 0.0

    @staticmethod
    def _bracket_offsets(shots: int, step: float, order: str) -> list[float]:
        """EV offsets: "0-+" = 0, -1, +1, -2, +2 ... (the camera's default
        order); "-0+" = from darkest to brightest."""
        k = max(1, (shots - 1) // 2)
        if order == "-0+":
            return [i * step for i in range(-k, k + 1)]
        out = [0.0]
        for i in range(1, k + 1):
            out += [-i * step, i * step]
        return out

    def _bracket_plan(self, cam: gp.Camera, param: str, shots: int, step: float, order: str):
        """(setting name, values in shooting order) or raises ValueError with
        a message for the photographer."""
        import math
        names = ["shutterspeed"] if param == "shutter" else ["exposurecompensation", "exposurecomp", "exposurebiascompensation"]
        widget, name = None, None
        for n in names:
            try:
                widget = cam.get_single_config(n)
                name = n
                break
            except gp.GPhoto2Error:
                continue
        if widget is None:
            raise ValueError("This camera doesn't offer " + ("shutter speed" if param == "shutter" else "exposure compensation") + " over USB.")
        try:
            if widget.get_readonly():
                raise ValueError("The camera won't let the app change " + ("shutter speed (use M mode, or bracket exposure compensation)." if param == "shutter" else "exposure compensation right now."))
        except gp.GPhoto2Error:
            pass
        current = str(widget.get_value())
        choices = [str(widget.get_choice(i)) for i in range(widget.count_choices())]

        def ev(v: str):
            if param == "shutter":
                secs = self._exposure_seconds(v)
                return math.log2(secs) if secs > 0 else None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        base = ev(current)
        if base is None:
            raise ValueError("Set a normal shutter speed first (not Bulb / Time)." if param == "shutter"
                             else "The camera's exposure compensation couldn't be read.")
        table = [(ev(c), c) for c in choices]
        table = [(e, c) for e, c in table if e is not None]
        values = []
        for off in self._bracket_offsets(shots, step, order):
            e, c = min(table, key=lambda ec: abs(ec[0] - (base + off)))
            if abs(e - (base + off)) > 0.2:
                raise ValueError(f"The camera can't go {off:+g} EV from where it is now -- "
                                 "fewer shots, a smaller step, or a setting nearer the middle.")
            values.append(c)
        return name, values

    def _do_bracket(self, cmd: dict):
        """Exposure bracket fired from the app: for each value, set the
        setting (shutter speed or exposure compensation), fire one shot,
        wait for the exposure; then put the setting back. The shots come in
        like any others. The window sends either explicit name + values, or
        param ("shutter" / "comp") + shots + step (EV) + order."""
        name = str(cmd.get("name") or "")
        values = [str(v) for v in (cmd.get("values") or [])]
        if not self.connected:
            self._emit({"type": "bracket", "state": "failed", "detail": "Camera disconnected."})
            return
        if name in MANAGED_SETTINGS:
            self._emit({"type": "bracket", "state": "failed", "detail": "That setting can't be bracketed."})
            return
        cam = self._session_for_command()
        if cam is None:
            self._emit({"type": "bracket", "state": "failed", "detail": "Camera disconnected."})
            return
        if not values:
            try:
                shots = max(2, min(9, int(cmd.get("shots") or 3)))
                step = max(0.3, min(3.0, float(cmd.get("step") or 1.0)))
                name, values = self._bracket_plan(cam, str(cmd.get("param") or "shutter"), shots, step,
                                                  str(cmd.get("order") or "0-+"))
            except ValueError as e:
                self._emit({"type": "bracket", "state": "failed", "detail": str(e)})
                self._end_command_session(cam)
                return
            except gp.GPhoto2Error as e:
                self._emit({"type": "bracket", "state": "failed", "detail": f"The camera didn't answer: {e}"})
                self._end_command_session(cam)
                return
        original = None
        try:
            original = cam.get_single_config(name).get_value()
        except gp.GPhoto2Error:
            pass
        n = len(values)
        log.info("bracket: %d shots on %s: %s (was %s)", n, name, values, original)
        self._emit({"type": "bracket", "state": "started", "count": n, "name": name})
        fired = 0
        try:
            for i, v in enumerate(values):
                if not self._set_quietly(cam, name, v):
                    self._emit({"type": "bracket", "state": "failed", "index": i + 1, "count": n,
                                "detail": f"The camera wouldn't take {name} = {v}."})
                    break
                with self._capture_lock:
                    self._pending_capture_times.append(time.time())
                got = self._fire_pending_captures(cam)
                fired += got
                if got == 0:
                    self._emit({"type": "bracket", "state": "failed", "index": i + 1, "count": n,
                                "detail": "The camera didn't fire."})
                    break
                self._emit({"type": "bracket", "state": "shot", "index": i + 1, "count": n, "value": v})
                # let the exposure finish before changing the setting again
                exp = self._exposure_seconds(v) if "shutter" in name else 0.0
                time.sleep(min(35.0, max(0.25, exp + 0.3)))
        finally:
            if original is not None:
                self._set_quietly(cam, name, original)
                actual = self._read_one_setting(cam, [name], name)
                self._emit({"type": "setting_changed", "name": name,
                            "value": actual["current"] if actual else None, "requested": original})
            if self._mode == "events":
                self._release_control_mode(cam, quiet=True)
                self._last_release_at = time.time()
            self._end_command_session(cam)
        self._emit({"type": "bracket", "state": "done", "count": n, "fired": fired})

    def _do_capture(self):
        """Shutter click(s) received while the worker was idle (not inside a
        scan): open a session, fire, release, close. Clicks that arrive
        during a scan are fired by that scan's checkpoints instead.

        Events mode: fires on the persistent session (no session setup at all),
        then releases the Nikon control mode."""
        if self._mode == "events":
            if self._cam is None:
                self._discard_pending_captures("Camera disconnected.")
                return
            self._fire_pending_captures(self._cam)
            self._release_control_mode(self._cam, quiet=True)
            self._last_release_at = time.time()
            return

        t_start = time.time()
        try:
            cam = gp.Camera()
            cam.init()
        except gp.GPhoto2Error as e:
            log.error("app capture: cam.init() FAILED after %.2fs: %s", time.time() - t_start, e)
            self._take_pending_captures()
            self._emit({"type": "error", "message": "Camera disconnected.", "detail": str(e)})
            self._mark_disconnected()
            return

        log.info("app capture: session init took %.2fs", time.time() - t_start)
        self._fire_pending_captures(cam)
        self._release_control_mode(cam)
        self._safe_exit(cam)

    # ---------------------------------------------------------------- download / save / preview

    def _save_and_register(self, name: str, data: bytes, t_detected: float | None = None,
                            preview_bytes: bytes | None = None,
                            capture: file_manager.Capture | None = None,
                            out: list | None = None, stream=None, timing=None):
        """Save already-fetched bytes under `name`, register for RAW+JPEG
        pairing, emit file_received/preview. Used by _fetch_from_camera / _scan_for_new_files
        (the shared detection path for both app-triggered and physical-
        shutter-triggered captures, via the polling scan).

        `preview_bytes`, if given, is used for the on-screen preview
        instead of `data` -- lets a much smaller embedded camera preview
        (see _fetch_from_camera / _scan_for_new_files) drive the live preview while the
        full-resolution `data` still gets saved to disk untouched.

        `out`: collect the window events in this list instead of sending them
        (the ordered preview pipeline sends them, in shot order)."""
        emit = out.append if out is not None else self._emit
        if t_detected is None:
            t_detected = time.time()
        base_name, ext = os.path.splitext(name)
        is_raw = ext.lower() in RAW_EXTENSIONS
        t_file_available = time.time()
        if capture is None:
            capture = self.registry.get_or_create(base_name)
        # Partner files share one folder; see Capture.dest_dir.
        dest_dir = capture.dest_dir or self._dest_dir_provider()
        capture.dest_dir = dest_dir

        try:
            saved_path = file_manager.save_bytes_safely(data, dest_dir, name)
            log.info("save_and_register: %s disk save took %.2fs", name, time.time() - t_file_available)
        except OSError as e:
            emit({
                "type": "error",
                "message": "Image captured but could not be saved to disk.",
                "detail": str(e),
            })
            return None

        t_saved = time.time()
        if is_raw:
            capture.raw_path = saved_path
            if capture.rating > 0:
                try:
                    file_manager.write_rating_xmp(capture.raw_path, capture.rating)
                except OSError as e:
                    log.warning("Failed to write rating XMP for %s: %s", capture.raw_path, e)
        else:
            capture.jpeg_path = saved_path

        if not self.registry.contains(capture):
            # A RAW from before "Start new session", finishing its copy into the
            # old session's folder. It's no longer in the filmstrip.
            log.info("save_and_register: %s saved to previous session folder %s", name, dest_dir)
            return capture

        if is_raw:
            received = self._file_received_event(capture, saved_path, True, t_detected, t_file_available, t_saved)
            emit(received)
            return capture
        self._announce_viewable(capture, name, saved_path, preview_bytes if preview_bytes is not None else data,
                                stream if preview_bytes is None else None, timing, t_detected,
                                t_file_available, t_saved, emit, "camera_jpeg")
        return capture

    @staticmethod
    def _file_received_event(capture, saved_path, is_raw, t_detected, t_file_available, t_saved):
        return {
            "type": "file_received",
            "capture": capture.to_dict(),
            "isRaw": is_raw,
            "path": str(saved_path),
            "timings": {
                "transferSec": round(t_file_available - t_detected, 3),
                "savedSec": round(t_saved - t_file_available, 3),
            },
        }

    def _announce_viewable(self, capture, name, saved_path, jpeg_bytes, stream, timing, t_detected,
                           t_file_available, t_saved, emit, source_label, extra_prepare: float = 0.0):
        """A new shot the window can show: preview + thumbnail from ONE decode,
        sent together with the file_received, so the thumbnail and the photo
        appear at the same moment."""
        base_name = capture.base_name
        received = self._file_received_event(capture, saved_path, False, t_detected, t_file_available, t_saved)
        preview_event = None
        if self.preview_source == config.PREVIEW_SOURCE_CAMERA_JPEG:
            preview_event = self._render_preview_event(capture, jpeg_bytes, source_label, stream)
            if preview_event is not None:
                received["thumbBase64"] = preview_event.pop("_thumbBase64", None)
        received["previewPending"] = preview_event is not None
        if preview_event is not None and timing is not None:
            timing["save"] = round(t_saved - t_file_available, 3)
            timing["prepare"] = round(preview_event["generationTimeSec"] + extra_prepare, 3)
            timing["ready"] = time.time()
            preview_event["timing"] = timing
            if timing.get("breakdown"):
                log.info("SHOT EVENTS %s: %s", base_name, timing["breakdown"])
            log.info("SHOT TIMING %s: camera %s | waited %.2fs | transfer %.2fs (%s, %.1f MB, camera busy %.2fs) "
                     "| save %.2fs | prepare %.2fs | total from %s %.2fs%s",
                     base_name, f"{timing['camera']:.2f}s" if timing["camera"] is not None else "n/a (camera shutter)",
                     timing["waited"] or 0, timing["transfer"], timing["method"] or "?", timing["bytes"] / 1e6,
                     timing["busy"], timing["save"], timing["prepare"],
                     "click" if timing["trigger"] else "announce",
                     timing["ready"] - (timing["trigger"] or timing["announced"] or timing["ready"]),
                     " (RAW only: camera JPEG from inside the RAW)" if capture.preview_from_raw else "")
        emit(received)
        if preview_event is not None:
            emit(preview_event)
        else:
            emit({"type": "error", "message": f"Preview for {name} could not be made."})
        self._start_focus_lookup(capture)  # background, after the shot is on screen

    def _save_raw_primary(self, name, data, t_detected, capture, out, timing):
        """A RAW with no JPEG (RAW-only shooting): save the RAW (unless SAVE TO
        is CARD), and show the JPEG the camera embedded in it -- no RAW decoding,
        so it's about as quick as a JPEG shot."""
        emit = out.append
        t_file_available = time.time()
        base_name = os.path.splitext(name)[0]
        if capture is None:
            capture = self.registry.get_or_create(base_name)
        dest_dir = capture.dest_dir or self._dest_dir_provider()
        capture.dest_dir = dest_dir
        saved_path = None
        if self.destination != "card":
            try:
                saved_path = file_manager.save_bytes_safely(data, dest_dir, name)
                capture.raw_path = saved_path
                if capture.rating > 0:
                    file_manager.write_rating_xmp(saved_path, capture.rating)
            except OSError as e:
                emit({"type": "error", "message": f"{name} could not be saved to disk.", "detail": str(e)})
        t_saved = time.time()
        t0 = time.time()
        jpeg = raw_preview.preview_jpeg(data)
        how = "camera JPEG inside the RAW"
        if jpeg is None:
            # Unusual RAW layout: exiftool, then macOS's RAW decoder (slow)
            src = saved_path
            if src is None:
                src = raw_render.cache_dir() / f"{capture.capture_id}.nef"
                src.write_bytes(data)
            rendered = raw_render.render(capture.capture_id, src)
            jpeg = rendered.read_bytes() if rendered is not None else None
            how = raw_render.source_of(capture.capture_id) or "decoded RAW"
        if jpeg is None:
            capture.jpeg_pending = False
            emit(self._file_received_event(capture, saved_path or name, True, t_detected, t_file_available, t_saved))
            emit({"type": "error", "message": f"{name}: couldn't make a picture from this RAW file."})
            return capture
        preview_path = raw_render.cache_dir() / f"{capture.capture_id}-camera.jpg"
        preview_path.write_bytes(jpeg)
        capture.jpeg_path = preview_path
        capture.preview_from_raw = True
        capture.jpeg_pending = False
        capture.raw_pending = False
        log.info("RAW only: %s shown from %s (found in %.3fs)", name, how, time.time() - t0)
        if not self.registry.contains(capture):
            return capture
        self._announce_viewable(capture, name, saved_path or preview_path, jpeg, None, timing, t_detected,
                                t_file_available, t_saved, emit, "raw_embedded", extra_prepare=time.time() - t0)
        return capture

    def _render_preview_event(self, capture, jpeg_bytes: bytes, source_label: str,
                              stream=None) -> dict | None:
        t0 = time.time()
        try:
            preview, thumb, tag = orientation.render_preview_and_thumb(jpeg_bytes, decoded=stream)
        except orientation.OrientationError as e:
            log.warning("preview for %s failed: %s", capture.base_name, e)
            return None
        self._preview_cache[(capture.capture_id, 2000)] = preview
        self._preview_cache[(capture.capture_id, 320)] = thumb
        took = time.time() - t0
        log.info("emit_preview: %s preview + thumbnail took %.2fs%s", capture.base_name, took,
                 " (decoded while downloading)" if stream is not None and stream.result(0) is not None else "")
        return {
            "type": "preview_ready",
            "captureId": capture.capture_id,
            "previewSource": source_label,
            "orientationTag": tag,
            "generationTimeSec": round(took, 3),
            "imageBase64": base64.b64encode(preview).decode("ascii"),
            "_thumbBase64": base64.b64encode(thumb).decode("ascii"),
        }

    @staticmethod
    def _is_busy(e) -> bool:
        return getattr(e, "code", None) == getattr(gp, "GP_ERROR_CAMERA_BUSY", -110) \
            or "busy" in str(e).lower()

    @classmethod
    def _file_get_with_retry(cls, cam: gp.Camera, folder: str, name: str, file_type, busy=None):
        """file_get, retrying if the camera answers "busy" (it can still be
        finishing writing the shot when its FILE_ADDED event has just fired).
        Retries every 50 ms (4.6: every 250 ms) for up to 5 s (the camera can
        stay busy that long while it writes a big RAW to the card)."""
        deadline = time.time() + 5.0
        while True:
            t_try = time.time()
            try:
                return cam.file_get(folder, name, file_type)
            except gp.GPhoto2Error as e:
                if cls._is_busy(e) and time.time() < deadline:
                    time.sleep(0.05)
                    if busy is not None:
                        busy[0] += time.time() - t_try
                    continue
                raise

    def _file_read_with_retry(self, cam: gp.Camera, folder: str, name: str, offset: int, view) -> int:
        deadline = time.time() + 3.0
        while True:
            t_try = time.time()
            try:
                return cam.file_read(folder, name, gp.GP_FILE_TYPE_NORMAL, offset, view)
            except gp.GPhoto2Error as e:
                if self._is_busy(e) and time.time() < deadline:
                    self._busy_sec += time.time() - t_try + 0.02
                    # the camera is busy taking a picture: fire any waiting click too
                    self._checkpoint(cam)
                    time.sleep(0.02)
                    continue
                raise

    def _raw_should_step_aside(self, cam: gp.Camera) -> bool:
        """Between two pieces of a RAW copy: has anything more urgent come up?"""
        if not self._cmd_queue.empty():
            return True
        files = self._collect_events(cam, 1)
        if files is None:
            return True  # camera gone -- the caller notices
        if files:
            self._event_backlog.extend(files)
            return True
        return False

    def _read_file(self, cam: gp.Camera, folder: str, name: str, pausable: bool = False,
                   on_piece=None):
        """Read one file off the card in pieces (PTP GetPartialObject) instead of
        in one go. Between pieces a shutter click is fired at once, and a RAW
        copy (pausable) steps aside for a new shot and resumes later from the same
        point. Returns the bytes, or _PAUSED. Cameras / libraries that can't read
        in pieces get the old one-go download."""
        if self._partial_read_ok is False or not hasattr(cam, "file_read") or (folder, name) in self._whole_only:
            return self._read_whole(cam, folder, name)
        key = (folder, name)
        state = self._raw_partial.pop(key, None)
        try:
            if state is not None:
                buf, offset = state
            else:
                size = int(cam.file_get_info(folder, name).file.size)
                if size <= 0:
                    return self._read_whole(cam, folder, name)
                buf, offset = bytearray(size), 0
            size = len(buf)
            kb = getattr(config, "DOWNLOAD_CHUNK_KB_RAW" if pausable else "DOWNLOAD_CHUNK_KB_JPEG", 1024)
            chunk = max(64, int(kb)) * 1024
            view = memoryview(buf)
            while offset < size:
                self._checkpoint(cam)
                if pausable and offset > 0 and self._raw_should_step_aside(cam):
                    if self._cam is None and self._mode == "events":
                        raise gp.GPhoto2Error(getattr(gp, "GP_ERROR", -1), "camera disconnected")
                    self._raw_partial[key] = (buf, offset)
                    return _PAUSED
                n = min(chunk, size - offset)
                got = self._file_read_with_retry(cam, folder, name, offset, view[offset:offset + n])
                if got <= 0:
                    raise gp.GPhoto2Error(getattr(gp, "GP_ERROR", -1), "camera returned no data")
                if on_piece is not None:
                    on_piece(view[offset:offset + got])
                offset += got
            if self._partial_read_ok is None:
                log.info("download: reading files in pieces (%d KB) -- shutter clicks and new shots "
                         "no longer wait for a whole file", chunk // 1024)
            self._partial_read_ok = True
            self._last_read_method = "in pieces"
            return bytes(buf)
        except (gp.GPhoto2Error, AttributeError, TypeError) as e:
            if self._cam is None and self._mode == "events":
                raise
            if self._partial_read_ok is None:
                self._partial_read_ok = False
                log.info("download: this camera/library can't read files in pieces (%s) -- "
                         "downloading whole files", e)
            else:
                log.warning("download: piece-wise read of %s failed (%s) -- trying it in one go", name, e)
            return self._read_whole(cam, folder, name)

    def _expected_size(self, cam: gp.Camera, folder: str, name: str):
        try:
            size = int(cam.file_get_info(folder, name).file.size)
            return size if size > 0 else None
        except (gp.GPhoto2Error, AttributeError, TypeError, ValueError):
            return None

    def _read_whole(self, cam: gp.Camera, folder: str, name: str) -> bytes:
        acc = [0.0]
        cam_file = self._file_get_with_retry(cam, folder, name, gp.GP_FILE_TYPE_NORMAL, busy=acc)
        self._busy_sec += acc[0]
        self._last_read_method = "whole file"
        data = bytes(bytearray(cam_file.get_data_and_size()))
        expected = None if folder == "/" else self._expected_size(cam, folder, name)
        if expected is not None and len(data) < expected:
            raise gp.GPhoto2Error(getattr(gp, "GP_ERROR", -1),
                                  f"incomplete transfer: {len(data)} of {expected} bytes")
        return data

    def _fetch_from_camera(self, cam: gp.Camera, folder: str, name: str, pausable: bool = False):
        """Download bytes for `name` from the camera (and, for JPEGs, try
        the embedded preview too). This is the camera-touching part and
        MUST stay sequential -- a single USB/PTP session can't handle
        concurrent requests. Returns (name, data, preview_bytes,
        t_detected) or None on failure (error already emitted).

        Deliberately separate from _save_and_register (disk write + PIL
        preview generation), which touches no camera state at all and
        can safely run in parallel across a burst of shots -- see
        _scan_for_new_files, where multiple fetched files get handed to
        the gallery thread pool together instead of processed one at a
        time, which was the main cause of a burst feeling like it arrived
        roughly one second apart per shot."""
        t_detected = time.time()
        # JPEGs: decode the preview while the file is still coming in (see
        # orientation.StreamingJpegPreview); picked up by _download_pending_jpegs.
        stream = None
        self._last_stream = None
        if (not pausable and os.path.splitext(name)[1].lower() not in RAW_EXTENSIONS
                and getattr(config, "DECODE_WHILE_DOWNLOADING", True)):
            stream = orientation.StreamingJpegPreview()
        try:
            data = self._read_file(cam, folder, name, pausable=pausable,
                                   on_piece=stream.feed if stream is not None else None)
            if data is _PAUSED:
                return _PAUSED
            self._last_stream = stream
            if stream is not None:
                stream.close()
            log.info("download: %s (%d bytes) took %.2fs", name, len(data), time.time() - t_detected)
        except gp.GPhoto2Error as e:
            if stream is not None:
                stream.close()
            log.warning("download: %s FAILED after %.2fs: %s", name, time.time() - t_detected, e)
            self._last_fetch_error = str(e) or type(e).__name__
            return None  # the caller puts it on the retry list -- never dropped

        # For JPEGs, try fetching the camera's own small embedded preview
        # (a separate, much smaller file meant for exactly this purpose)
        # instead of decoding the full-resolution file client-side. Purely
        # an optimization for how the live preview is generated -- the
        # full `data` above is still what gets saved to disk either way.
        preview_bytes = None
        ext = os.path.splitext(name)[1].lower()
        if ext not in RAW_EXTENSIONS and getattr(config, "FETCH_EMBEDDED_PREVIEW", False):
            try:
                t_prev = time.time()
                preview_file = cam.file_get(folder, name, gp.GP_FILE_TYPE_PREVIEW)
                candidate = bytes(bytearray(preview_file.get_data_and_size()))
                if candidate:
                    long_edge = orientation.get_long_edge(candidate)
                    log.info("download: %s embedded preview (%d bytes, %sp long edge) took %.2fs",
                              name, len(candidate), long_edge, time.time() - t_prev)
                    if long_edge is not None and long_edge >= config.MIN_EMBEDDED_PREVIEW_LONG_EDGE:
                        preview_bytes = candidate
                    else:
                        log.info("download: %s embedded preview too small for main display "
                                 "(min %d) -- using full JPEG instead",
                                 name, config.MIN_EMBEDDED_PREVIEW_LONG_EDGE)
            except gp.GPhoto2Error as e:
                log.info("download: %s no embedded preview available (%s) -- using full JPEG", name, e)

        # (4.8 deleted "computer" files from the camera's memory here. Removed in
        # 4.8.1: the camera frees its memory itself once a file is transferred,
        # and a delete could hit the next file if the camera reuses the slot.)
        if (folder, name) in self._retry_attempts:
            self._retry_succeeded((folder, name))
        return self._display_name(folder, name), data, preview_bytes, t_detected

    def _send_image_for_capture(self, capture_id: str, max_dimension: int, quality: int, event_type: str):
        """Read the saved JPEG for a past capture off disk and emit a
        resized version -- used for both filmstrip thumbnails (small,
        fast) and re-viewing a past shot in the main preview (larger).
        Deliberately does NOT touch the camera at all; this only reads a
        file this service already saved earlier.

        Caches the generated result per (captureId, max_dimension) so
        navigating back to a shot already viewed is instant instead of
        re-decoding/re-resizing from scratch every time."""
        cache_key = (capture_id, max_dimension)
        cached = self._preview_cache.get(cache_key)
        if cached is not None:
            log.info("%s: cache hit for %s", event_type, capture_id)
            self._emit({
                "type": event_type,
                "captureId": capture_id,
                "imageBase64": base64.b64encode(cached).decode("ascii"),
                "maxDimension": max_dimension,
            })
            return

        cap = self.registry.get_by_id(capture_id)
        if cap is None or not cap.jpeg_path:
            self._emit({
                "type": "error",
                "message": "No JPEG available for that shot.",
            })
            return
        try:
            with open(cap.jpeg_path, "rb") as f:
                jpeg_bytes = f.read()
            t0 = time.time()
            image_bytes = orientation.render_oriented_preview_jpeg(
                jpeg_bytes, max_dimension=max_dimension, quality=quality)
            log.info("%s: generation for %s took %.2fs", event_type, cap.base_name, time.time() - t0)
        except (OSError, orientation.OrientationError) as e:
            self._emit({
                "type": "error",
                "message": "Could not load that image.",
                "detail": str(e),
            })
            return

        if max_dimension <= 2000:  # don't hoard ~10 MB full-res images in memory
            self._preview_cache[cache_key] = image_bytes
        self._emit({
            "type": event_type,
            "captureId": cap.capture_id,
            "imageBase64": base64.b64encode(image_bytes).decode("ascii"),
            "maxDimension": max_dimension,
        })

    # ---------------------------------------------------------------- sessions / status helpers

    def _emit_raw_queue(self):
        self._emit({"type": "raw_queue", "count": len(self._pending_raw)})

    def _emit_lcd_review(self):
        self._emit({"type": "lcd_review", "enabled": self.lcd_review, "policy": self.control_policy,
                    "supported": self.lcd_review_supported})

    def session_folder(self):
        return self._session.get() if self._session is not None else self._dest_dir_provider()

    def _emit_session(self):
        folder = self.session_folder()
        self._emit({"type": "session", "folder": folder.name, "path": str(folder)})

    def _start_new_session(self):
        """"Start new session": empty the filmstrip and send new photos to a new
        dated folder. Photos already saved stay where they are; RAWs still on the
        card finish copying into their OWN session folder (see _pending_raw_owner)."""
        if self._session is None:
            self._emit({"type": "error", "message": "New session isn't available in this mode."})
            return
        old = self.session_folder()
        rated = [c for c in self.registry.all_captures_newest_first()
                 if c.rating > 0 and c.raw_path is None and c.card_raw is not None]
        new = self._session.new_session()
        removed = self.registry.reset()
        if rated:  # their RAWs are copied into the OLD session folder, next to their JPEGs
            self._cmd_queue.put({"type": "_queue_rated", "captures": rated})
        self._preview_cache.clear()
        with self._focus_lock:
            self._focus_futures.clear()
        log.info("New session: %s (previous: %s, %d capture(s) cleared from the strip, "
                 "%d RAW(s) still queued for the previous session)",
                 new, old, len(removed), len(self._pending_raw))
        self._emit({"type": "session_started", "folder": new.name, "path": str(new),
                    "previousFolder": old.name})
        self._emit({"type": "gallery", "captures": []})
        self._emit_raw_queue()

    # ---------------------------------------------------------------- focus checker

    def _start_focus_lookup(self, capture: file_manager.Capture):
        """Read the AF point for a newly saved JPEG in the background, so the
        focus checker is ready by the time the photographer looks."""
        if not capture.jpeg_path:
            return None
        path = capture.raw_path if capture.preview_from_raw and capture.raw_path else capture.jpeg_path
        with self._focus_lock:
            fut = self._focus_futures.get(capture.capture_id)
            if fut is None:
                fut = self._focus_executor.submit(focus.focus_for_file, path)
                self._focus_futures[capture.capture_id] = fut
        return fut

    def get_focus(self, capture_id: str, timeout: float = 25.0) -> dict | None:
        """Called from the HTTP server thread. None = unknown capture."""
        cap = self.registry.get_by_id(capture_id)
        if cap is None:
            return None
        if not cap.jpeg_path:
            return {"found": False, "primary": None, "others": [], "label": "",
                    "reason": "This shot has no JPEG yet."}
        fut = self._start_focus_lookup(cap)
        if fut.cancel():
            # Still waiting in line behind other shots' lookups: this is the one on
            # screen, so read it right now instead.
            result = focus.focus_for_file(cap.raw_path if cap.preview_from_raw and cap.raw_path else cap.jpeg_path)
            done = concurrent.futures.Future()
            done.set_result(result)
            with self._focus_lock:
                self._focus_futures[capture_id] = done
            return result
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            return {"found": False, "primary": None, "others": [], "label": "",
                    "reason": "Still reading the focus point — try again in a moment."}
        except Exception as e:  # noqa: BLE001
            log.error("focus lookup failed for %s: %r", cap.base_name, e)
            return {"found": False, "primary": None, "others": [], "label": "",
                    "reason": "Couldn't read the focus point for this shot."}

    # ---------------------------------------------------------------- images for the HTTP server

    def get_jpeg_path(self, capture_id: str):
        cap = self.registry.get_by_id(capture_id)
        return cap.jpeg_path if cap is not None else None

    def get_preview_jpeg(self, capture_id: str, max_dimension: int = 2000) -> bytes | None:
        """Upright, resized JPEG for the main view (cached). None if unavailable."""
        cache_key = (capture_id, max_dimension)
        cached = self._preview_cache.get(cache_key)
        if cached is not None:
            return cached
        cap = self.registry.get_by_id(capture_id)
        if cap is None or not cap.jpeg_path:
            return None
        with open(cap.jpeg_path, "rb") as f:
            src = f.read()
        out = orientation.render_oriented_preview_jpeg(src, max_dimension=max_dimension, quality=88)
        if max_dimension <= 2000:
            self._preview_cache[cache_key] = out
        return out

    # ---------------------------------------------------------------- RAW view (HTTP server)

    def get_raw_full_path(self, capture_id: str):
        """Full-size JPEG rendering of the shot's RAW (slow the first time; see
        raw_render). None if the RAW isn't copied yet or can't be rendered."""
        cap = self.registry.get_by_id(capture_id)
        if cap is None or not cap.raw_path:
            return None
        return raw_render.render(capture_id, cap.raw_path)

    def get_raw_preview_jpeg(self, capture_id: str, max_dimension: int = 2000) -> bytes | None:
        cache_key = (capture_id, max_dimension, "raw")
        cached = self._preview_cache.get(cache_key)
        if cached is not None:
            return cached
        path = self.get_raw_full_path(capture_id)
        if path is None:
            return None
        out = orientation.render_oriented_preview_jpeg(Path(path).read_bytes(),
                                                        max_dimension=max_dimension, quality=88)
        if max_dimension <= 2000:
            self._preview_cache[cache_key] = out
        return out

    def _emit_preview(self, capture: "file_manager.Capture", jpeg_bytes: bytes, source_label: str):
        t0 = time.time()
        try:
            preview_bytes = orientation.render_oriented_preview_jpeg(jpeg_bytes)
        except orientation.OrientationError as e:
            self._emit({
                "type": "error",
                "message": "Preview generation failed.",
                "detail": str(e),
            })
            return

        self._emit({
            "type": "preview_ready",
            "captureId": capture.capture_id,
            "previewSource": source_label,
            "orientationTag": orientation.detect_orientation_tag(jpeg_bytes),
            "generationTimeSec": round(time.time() - t0, 3),
            "imageBase64": base64.b64encode(preview_bytes).decode("ascii"),
        })
        log.info("emit_preview: generation took %.2fs total (from %d input bytes)", time.time() - t0, len(jpeg_bytes))
