"""
Central configuration for the CameraTether native service.

Kept deliberately isolated from application logic (per project convention)
so paths/ports/behavior can be tuned without touching camera or websocket code.
"""
from __future__ import annotations

import os
from pathlib import Path

# --- Version (shown in the top bar; the DMG build reads it from here too) ---
APP_VERSION = "4.14.0"

# --- Networking ---
# Bind strictly to localhost. Never expose this to the public network.
WS_HOST = "127.0.0.1"
WS_PORT = 8765
# If another program on the Mac already uses WS_PORT, the service picks the
# first free port in this range instead; the window asks /service.json which.
WS_PORT_FALLBACKS = range(8767, 8800)
HTTP_PORT = 8766  # serves browser_ui/ as static files

# --- Storage ---
# Default destination for captured files. The photographer can override this
# per-session via the browser UI (Phase 10+); this is just the fallback.
DEFAULT_DESTINATION = Path.home() / "Desktop"

# Filenames are preserved as the camera names them, unless explicitly
# overridden. Never overwrite an existing file on collision.
PRESERVE_ORIGINAL_FILENAME = True
FILENAME_PREFIX = ""  # optional, off by default

# --- Preview source ---
# Three explicit, non-overlapping modes. Phase 4 implements CAMERA_JPEG only;
# EMBEDDED_RAW_JPEG and DECODE_RAW are Phase 5/9 and will plug into
# file_manager.PreviewPipeline without touching this file.
PREVIEW_SOURCE_CAMERA_JPEG = "camera_jpeg"
PREVIEW_SOURCE_EMBEDDED_RAW_JPEG = "embedded_raw_jpeg"
PREVIEW_SOURCE_DECODE_RAW = "decode_raw"

DEFAULT_PREVIEW_SOURCE = PREVIEW_SOURCE_CAMERA_JPEG

# A camera's embedded PTP preview (used for speed -- see
# camera_worker._download_and_register) is only used for the main preview
# window if its long edge is at least this many pixels; otherwise it's too
# small/blurry when displayed large and the full JPEG is used instead
# (slower, but correct quality). This does NOT affect filmstrip thumbnails,
# which are small enough that even a tiny embedded preview looks fine.
MIN_EMBEDDED_PREVIEW_LONG_EDGE = 1200

# --- Camera polling ---
# How often to attempt (re)detection when no camera is connected.
DETECT_POLL_INTERVAL_SEC = 2.0

# --- Capture detection polling ---
# How often the idle loop checks the camera's file storage for new files.
# This ONLY affects physical-shutter-triggered capture detection latency
# -- app-triggered captures are also detected via this same loop now
# (see camera_worker._do_capture), since both trigger paths converge on
# the same polling-based detection.
#
# History: pushed down to 0.5s for lower latency, then backed off to
# 1.0s after the camera actually dropped off USB entirely during a test
# session at 0.5s (confirmed via Terminal log: "Could not find the
# requested device on the USB port" / "Unknown model", followed by a
# repeat disconnect shortly after reconnecting). Not conclusively proven
# that 0.5s caused it rather than just extended heavy use, but the
# spec's own stated priority is reliability over feature/speed, so this
# errs toward less aggressive polling. If disconnects keep happening
# even at this value, that points to something other than polling
# frequency (cable, port, camera-side heat/power) and this can likely
# be safely lowered again.
# History: backed off from 0.5s to 1.0s earlier after an observed USB
# disconnect during heavy polling. Since then, a free-space pre-check
# (camera_worker._get_total_free_kbytes) made most idle scans cheap
# (~0.47s instead of ~4s+), so lowering this again mainly shortens the
# wait BEFORE that cheap check runs, not the check itself -- lower risk
# than the original 0.5s attempt, which was before that pre-check
# existed. Still worth confirming physical shutter and connection
# stability hold up over an extended session at this value.
SCAN_POLL_INTERVAL_SEC = 0.4

# --- Capture detection mode ---
# "events" (default): ONE persistent camera session; the camera announces every
#   new file (physical shutter or app) with an event, so detection speed does not
#   depend on how many files are on the card.
# "polling": the older list-and-diff scan (slower as the card fills). Kept as a
#   fallback -- switch with the CAMERATETHER_DETECTION environment variable or here.
DETECTION_MODE = os.environ.get("CAMERATETHER_DETECTION", "events")

# Events mode tuning (the defaults are what was verified on the D810):
EVENT_POLL_MS = 100   # how long each wait_for_event call waits (max delay before a click is fired); Capture One polls every ~100 ms
EVENT_DRAIN_MS = 40   # after an event, keep reading until the camera is quiet for this long
# How often the Nikon "controlmode" release runs while idle (keeps the physical shutter live):
CONTROLMODE_RELEASE_INTERVAL_SEC = 2.0
# Warning-only missed-shot check: card free space is sampled this often, and if it drops
# with no new-file event for INTEGRITY_MISSED_SHOT_SEC, a warning is shown.
INTEGRITY_CHECK_INTERVAL_SEC = 5.0
# battery + card space report to the window (warnings), while idle
HEALTH_CHECK_INTERVAL_SEC = 60.0
INTEGRITY_MISSED_SHOT_SEC = 30.0
# Nikon bodies need wait_for_event() pumped immediately after trigger_capture() to
# actually complete the capture -- issuing any other PTP command first (even just
# reading a config value) can stall it. This bounds that pump, per shot.
POST_TRIGGER_PUMP_SEC = 4.0  # (only used by the libgphoto2 fallback trigger)
# --- Speed: shooting from the app (v4.5) ---
# App shots are fired straight away (no waiting for the files).
# v4.6 held ALL JPEG downloads back while clicks kept coming (for this long after
# the last click), which is what made app shooting arrive in big dumps. Since 4.7
# downloads are read in small pieces and a click is fired between two pieces, so
# JPEGs keep coming in one at a time while you shoot. 0 = never hold them back.
JPEG_DEFER_AFTER_APP_SHOT_SEC = 0.0
# Files are read off the card in pieces of this size. Between two pieces a
# shutter click is fired, and a RAW copy steps aside for a new shot.
DOWNLOAD_CHUNK_KB_JPEG = 1024
DOWNLOAD_CHUNK_KB_RAW = 2048
# Start decoding the on-screen preview while the JPEG is still downloading
# (saves roughly the decode time per shot). Falls back automatically if a file
# can't be decoded that way; False = always decode after the download.
DECODE_WHILE_DOWNLOADING = True
# After the camera announces a new file, keep collecting announcements for at most
# this long before downloading (so a JPEG+RAW pair is seen together, but a stream
# of camera notices can never hold a finished shot back).
EVENT_DRAIN_MAX_MS = 150
# If the camera says "busy" (still finishing the previous frame), keep retrying
# the shutter command for up to this long.
DIRECT_TRIGGER_BUSY_SEC = 5.0
# Also download the tiny thumbnail the camera stores with each JPEG. On the D810
# it's 160 px (always too small to use), so it's off: one less transfer per shot.
FETCH_EMBEDDED_PREVIEW = False
# When quitting with RAW files still queued (see RAW_DEFER_IDLE_SEC below), the app
# copies them before actually exiting rather than stranding them on the card --
# bounded by this many seconds. Whatever is still queued when this runs out logs a
# warning and stays on the card (still safe, just not yet copied).
SHUTDOWN_RAW_DRAIN_MAX_SEC = 60.0

# --- Speed: deferred RAW downloads ---
# RAW files (~50 MB each) are copied off the card only after this many seconds
# with no new shot and no shutter click. Until then they sit safely on the
# camera's card, and the shutter and JPEG previews never queue behind a big
# transfer. Set to 0 to copy RAWs immediately, as before.
RAW_DEFER_IDLE_SEC = 3.0
# "COPY RAW" switch in the app (starting value; the app remembers your choice).
# Off = only the JPEGs come to the computer; the RAWs stay on the card.
COPY_RAW_DEFAULT = True
# SAVE TO switch (4.8), replaces COPY RAW (the app remembers your choice):
#   "card"     = the camera saves to its card; the app shows the JPEG and keeps a
#                copy of it; RAW files stay on the card (was COPY RAW off)
#   "both"     = on the card AND copied to the computer, RAW included (was COPY RAW on)
#   "computer" = straight from the camera's memory to the computer, nothing on the
#                card (works with no card in the camera); RAWs are always copied
DESTINATION_DEFAULT = "both"
# RAW-only shooting: a RAW that arrives with no JPEG within this long is shown
# from the JPEG the camera embeds in it (see raw_preview.py). Once the app has
# seen that the camera is saving RAW only, later shots don't wait at all.
RAW_ONLY_GRACE_SEC = 0.35

# --- Live view (4.9) ---
# Frames are grabbed between camera events; at most this many per second.
LIVEVIEW_MAX_FPS = 30
# How long each check for new shots waits between two live view frames.
LIVEVIEW_EVENT_POLL_MS = 1
# If the camera sends no frame for this long (not counting the moments right
# after a shot), live view is turned off with a message saying why.
LIVEVIEW_GIVE_UP_SEC = 5.0
# Show the camera's focus point on the live picture and move it with a click
# (reads each frame's header directly -- see ptp_raw.py). False = 4.9 behaviour.
LIVEVIEW_FOCUS_POINT = True

# --- Connecting to a card that already has photos on it ---
# The camera library has to read the whole folder a new photo lands in the
# first time it sees one (every file's details, one by one). Done right at
# connect instead, while the app shows "Getting the card ready", so the first
# shot comes in without that pause.
PRIME_CARD_INDEX_AT_CONNECT = True

# --- Camera's own screen (image review + Play button on the camera) ---
# Default for the "Review on camera screen" switch in the app (the app remembers
# your last choice per browser; this is only the starting value).
#
# Why this matters: libgphoto2's "controlmode" write sends Nikon's
# ChangeCameraMode command, and every time the camera receives it, it leaves
# whatever it is showing -- image review, or playback you started with the
# Play button. v4.1/4.2 sent it every 2 s "to keep the shutter alive". The
# camera is only actually put in PC mode (a) when the connection opens and
# (b) when the APP fires the shutter, so with the switch ON the release is
# sent only then -- the same thing Capture One does. Also with it ON:
#   * the camera's Image Review setting is turned on at connect,
#   * RAW copies wait at least LCD_REVIEW_HOLD_SEC after the last shot,
#   * the card free-space check runs every 30 s instead of every 5 s.
CAMERA_LCD_REVIEW_DEFAULT = True  # (superseded by CONTROL_POLICY_DEFAULT)

# Camera link (Nikon control mode), chosen in the app under "Camera link":
#   "c1"     = Capture One style: Application Mode 1, no control-mode command,
#              shots fired directly (camera shutter + Play + app shutter)
#   "camera" = release to camera mode after connect/shots (shutter works; D810
#              Play button locked while connected)
#   "leave"  = send no mode command at all (what Capture One appears to do)
#   "pc"     = hold remote-control mode (D810: camera shutter locked)
CONTROL_POLICY_DEFAULT = "c1"
LCD_REVIEW_HOLD_SEC = 8.0
# Safety net: if the camera's own shutter button ever stops responding while
# the switch is on, set this to e.g. 30 to re-send the release every 30 s of
# idle time (it will then interrupt playback that often). 0 = never.
# The "UNLOCK CAMERA" button in the Camera Settings panel sends it on demand.
LCD_REVIEW_KEEPALIVE_SEC = 0

# How often to ask the camera "anything new?" once idle. 0 = continuously
# (fastest shot detection). A value like 1.0 sends almost no USB traffic
# between shots, which some Nikon bodies need for their Play button / image
# review to work while connected. The Camera Screen Test in the app can set
# this for you (the app remembers it); this is only the starting value.
EVENT_IDLE_INTERVAL_SEC = 0.0

# --- macOS Image Capture helper ---
# Clear macOS's own camera helper (ptpcamerad / PTPCamera) right before each
# connection attempt so libgphoto2 can open the camera. Never done while
# connected (that locked the camera's Play button -- see camera_worker).
CLEAR_MACOS_CAMERA_HELPER = True

# --- exiftool location ---
# When running as CameraTether.app, the launcher points this at the copy of
# exiftool bundled inside the app, so nothing has to be installed on the Mac.
# Unset when running from source -- file_manager then falls back to PATH and
# the usual Homebrew / installer locations.
EXIFTOOL_PATH = os.environ.get("CAMERATETHER_EXIFTOOL") or None

# --- Diagnostics ---
LOG_LEVEL = os.environ.get("CAMERATETHER_LOG_LEVEL", "INFO")
