#!/bin/bash
# Started by CameraTether.app (Contents/MacOS/CameraTether). Finds a Python on
# this Mac that already has the camera library (gphoto2) and Pillow, then runs
# the CameraTether service with it. Output goes to
# ~/Library/Logs/CameraTether/CameraTether.log.
#
# To force a specific Python, put its full path on the first line of
#   ~/Library/Application Support/CameraTether/python_path.txt
# Exit code 3 = no suitable Python found (the app shows a message).

RES="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$RES/app"
VENDOR="$APP_DIR/vendor"
SETTINGS_DIR="$HOME/Library/Application Support/CameraTether"
OVERRIDE_FILE="$SETTINGS_DIR/python_path.txt"

# Apps opened from Finder get a bare PATH; add the usual install locations so
# helper tools resolve the same way they do in Terminal.
export PATH="/usr/local/bin:/opt/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
unset PYTHONHOME PYTHONPATH PYTHONSTARTUP VIRTUAL_ENV
export PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1

echo "== Snap (camera engine) $(date '+%Y-%m-%d %H:%M:%S') on macOS $(sw_vers -productVersion 2>/dev/null) ($(uname -m))"

# The Apple Silicon build carries its own Python + camera library in
# Resources/python. Files copied from a disk image arrive "quarantined", and
# macOS refuses to run a quarantined helper program even after the app itself
# was allowed -- so clear that mark from the app's own files (quietly; this
# only works when the app is in a folder you can write to, e.g. Applications).
APP_BUNDLE="$(cd "$RES/../.." && pwd)"
if [ -d "$RES/python" ] && xattr -p com.apple.quarantine "$RES/python/bin/python3" >/dev/null 2>&1; then
    echo "clearing the download quarantine from the app's own files"
    xattr -dr com.apple.quarantine "$APP_BUNDLE" 2>/dev/null || true
fi

candidates=()
# 1. the Python built into this app (Apple Silicon build)
[ -x "$RES/python/bin/python3" ] && candidates+=("$RES/python/bin/python3")
if [ -n "${CAMERATETHER_PYTHON:-}" ]; then candidates+=("$CAMERATETHER_PYTHON"); fi
if [ -f "$OVERRIDE_FILE" ]; then
    p="$(head -n 1 "$OVERRIDE_FILE" | tr -d '\r')"
    [ -n "$p" ] && candidates+=("$p")
fi
# The private environment setup.sh creates next to a source copy of CameraTether.
# (Only home and Desktop are searched: looking inside Documents/Downloads would
# make macOS ask for folder access on every launch.)
for d in "$HOME"/CameraTether* "$HOME"/Desktop/CameraTether* "$HOME"/Desktop/*/CameraTether*; do
    [ -x "$d/.venv/bin/python3" ] && candidates+=("$d/.venv/bin/python3")
done
# A common Python location, then the usual
# python.org / MacPorts / Homebrew locations, newest first.
candidates+=("/usr/local/bin/python3")
for v in 3.14 3.13 3.12 3.11 3.10 3.9; do
    candidates+=("/Library/Frameworks/Python.framework/Versions/$v/bin/python3")
done
for v in 3.14 3.13 3.12 3.11 3.10 3.9; do
    candidates+=("/opt/local/bin/python$v" "/usr/local/bin/python$v" "/opt/homebrew/bin/python$v")
done
candidates+=("/opt/local/bin/python3" "/opt/homebrew/bin/python3")
# Apple's /usr/bin/python3 only if the developer tools are really installed
# (otherwise running it pops up an "install developer tools" dialog).
if [ -d /Library/Developer/CommandLineTools/usr/bin ] || [ -d /Applications/Xcode.app ]; then
    candidates+=("/usr/bin/python3")
fi

PROBE='import sys
assert sys.version_info >= (3, 9), "Python %s is too old (need 3.9+)" % sys.version.split()[0]
import gphoto2, PIL
print("%s | gphoto2 %s | Pillow %s" % (sys.version.split()[0], getattr(gphoto2, "__version__", "?"), PIL.__version__))'

PY=""
tried=""
for c in "${candidates[@]}"; do
    [ -x "$c" ] || continue
    case " $tried " in *" $c "*) continue ;; esac
    tried="$tried $c"
    if info="$("$c" -c "$PROBE" 2>&1)"; then
        PY="$c"
        echo "Using $PY  ($info)"
        break
    else
        echo "  skipped $c: $(printf '%s' "$info" | tail -n 1)"
    fi
done

if [ -z "$PY" ]; then
    echo
    echo "ERROR: none of the Pythons on this Mac has both the camera library (gphoto2) and Pillow."
    echo "Checked:${tried:- (no Python found)}"
    echo "If it's installed somewhere else, put that python3's full path in:"
    echo "  $OVERRIDE_FILE"
    exit 3
fi

# websockets: prefer this Mac's own copy, fall back to the one inside the app.
if ! "$PY" -c "import websockets" >/dev/null 2>&1; then
    echo "websockets not installed for $PY -- using the copy inside the app"
    export PYTHONPATH="$VENDOR"
else
    unset PYTHONPATH
fi

# exiftool: use the copy inside the app (runs on the Perl built into macOS).
if [ -z "${CAMERATETHER_EXIFTOOL:-}" ] && [ -x "$RES/exiftool/exiftool" ]; then
    export CAMERATETHER_EXIFTOOL="$RES/exiftool/exiftool"
fi

cd "$APP_DIR/native_service" || exit 1
exec "$PY" main.py
