"""
Settings for Snap's TimeLapse Mode (engine 4.12+).

Kept apart from config.py on purpose: Snap's own settings are not touched by
TimeLapse Mode. Only the two values below are shared with Snap.
"""
from pathlib import Path

from config import APP_VERSION, DEFAULT_DESTINATION  # noqa: F401  (Snap's own values)

APP_NAME = "Snap"
# Prefs, the "a timelapse was running" note and import indexes live here.
SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "Snap" / "TimeLapse"

# A timelapse is saved in its own folder next to Snap's session folders
# (the Desktop unless you choose another folder in the TimeLapse panel).
SESSION_NAME_FORMAT = "Snap TimeLapse %Y-%m-%d %H%M%S"
FRAME_PREFIX = "TL"            # frames from the camera's memory: TL_000001.JPG / TL_000001.NEF
DEFAULT_INTERVAL_SEC = 10.0
ABSOLUTE_MIN_INTERVAL_SEC = 1.0
# Before any frame has been timed, the shortest interval allowed is the
# exposure plus this much (capture + transfer on a D810 over USB 3 is ~1.5 s).
UNMEASURED_OVERHEAD_SEC = 2.0
# Once frames have been timed: shortest interval = slowest recent frame x this.
CYCLE_SAFETY_FACTOR = 1.25
# A fired frame that hasn't arrived after this long (plus its exposure) counts as missed.
FRAME_TIMEOUT_SEC = 25.0
# How long a RAW may trail its JPEG before the frame counts as complete anyway.
RAW_TRAIL_SEC = 6.0
# Settings changes waiting for the camera: give up (and say so) after this long.
SETTING_APPLY_TIMEOUT_SEC = 20.0
# Disk space (the computer's disk): warn below this, pause the timelapse below the stop level.
DISK_WARN_GB = 20.0
DISK_WARN_HOURS = 6.0
DISK_STOP_GB = 2.0
DISK_CHECK_SEC = 30.0
# While a timelapse runs, decoded previews kept in memory (Snap keeps all of
# them otherwise -- 10,000 frames would not fit).
PREVIEW_CACHE_ITEMS = 120
# After a crash, a running timelapse resumes on its own after this many seconds
# (the window offers Resume / Not now in the meantime).
AUTO_RESUME_SEC = 45
