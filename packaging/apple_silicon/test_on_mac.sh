#!/bin/bash
# Checks the Apple Silicon build on the build Mac (no camera there):
#   1. engine tests with the app's own Python (fake camera, fake TetherGallery)
#   2. the app itself: opens, finds its Python + camera library, engine answers
#   3. screenshots of the main window, the Wireless pane and each Settings tab
# Results in dist/check/ (summary.txt + PNGs). Exit 1 if a check fails.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
APP="$(cat "$ROOT/build/as/app_path")"
RES="$APP/Contents/Resources"
PY="$RES/python/bin/python3"
OUT="$ROOT/dist/check"
rm -rf "$OUT" && mkdir -p "$OUT"
SUM="$OUT/summary.txt"
fails=0
note() { echo "$*" | tee -a "$SUM"; }

note "== Snap Apple Silicon check $(date '+%Y-%m-%d %H:%M') on macOS $(sw_vers -productVersion) ($(uname -m))"
note "   app Python: $("$PY" -c 'import sys, gphoto2, PIL, websockets; print(sys.version.split()[0], "| gphoto2", gphoto2.__version__, "| Pillow", PIL.__version__, "| websockets", websockets.__version__)')"
note "   window binary: $(file -b "$APP/Contents/MacOS/Snap")"

cd "$ROOT/packaging/tests"
for t in tl_engine_test tg_engine_test tg_earlier_test; do
    TEST_EXIFTOOL="$RES/exiftool/exiftool" TL_FFMPEG="$RES/ffmpeg/ffmpeg" "$PY" "$t.py" > "$OUT/$t.txt" 2>&1
    rc=$?
    note "   $t: $( [ $rc -eq 0 ] && echo PASSED || echo "FAILED (exit $rc)") -- $(grep -c '^  ok' "$OUT/$t.txt") ok, $(grep -c '^  FAIL' "$OUT/$t.txt") failed"
    grep '^  FAIL' "$OUT/$t.txt" | sed 's/^/      /' | tee -a "$SUM"
    [ $rc -eq 0 ] || fails=$((fails + 1))
    pkill -f "run_fake_service.py" 2>/dev/null; pkill -f "fake_tethergallery" 2>/dev/null; sleep 2
done

LOG="$HOME/Library/Logs/Snap/Snap.log"
run_app() {   # $1 = SNAP_SHOW value ("" = plain), $2 = screenshot name
    pkill -x Snap 2>/dev/null; pkill -f "native_service/main.py" 2>/dev/null; sleep 2
    SNAP_SHOW="$1" "$APP/Contents/MacOS/Snap" > "$OUT/app-$2.txt" 2>&1 &
    local pid=$!
    sleep 12
    screencapture -x "$OUT/$2.png" 2>/dev/null || note "   (screenshot $2 not possible)"
    local alive=yes; kill -0 $pid 2>/dev/null || alive=no
    kill $pid 2>/dev/null; sleep 3; kill -9 $pid 2>/dev/null
    pkill -f "native_service/main.py" 2>/dev/null
    echo $alive
}

alive="$(run_app "" "1-main-window")"
note "   app stays open: $alive"
[ "$alive" = yes ] || fails=$((fails + 1))
if grep -q "Using $RES/python/bin/python3" "$LOG" 2>/dev/null; then
    note "   engine started with the app's own Python + camera library"
else
    note "   ENGINE DID NOT START with the app's Python. Log:"; tail -n 30 "$LOG" 2>/dev/null | tee -a "$SUM"
    fails=$((fails + 1))
fi
cp "$LOG" "$OUT/engine-log.txt" 2>/dev/null
run_app "wireless" "2-wireless-pane" >/dev/null
for tab in general appearance wireless timelapse keys; do
    run_app "settings:$tab" "3-settings-$tab" >/dev/null
done
note "   screenshots: $(ls "$OUT"/*.png 2>/dev/null | wc -l | tr -d ' ')"
note "== $( [ $fails -eq 0 ] && echo 'ALL CHECKS PASSED' || echo "$fails CHECK(S) FAILED")"
exit $( [ $fails -eq 0 ] && echo 0 || echo 1 )
