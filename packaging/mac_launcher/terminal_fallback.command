#!/bin/bash
# Backup way to run CameraTether in a Terminal window, in case the app itself
# won't open. Uses the installed app's files. Close this window (or press
# Ctrl+C) to stop -- queued RAW files are copied before it exits.
APP="/Applications/Snap.app"
[ -d "$APP" ] || APP="$(cd "$(dirname "$0")" && pwd)/Snap.app"
if [ ! -d "$APP" ]; then
    echo "Drag Snap into Applications first."
    read -r -p "Press Return to close..." _
    exit 1
fi
killall -q PTPCamera ptpcamerad "Image Capture Extension" 2>/dev/null
( for i in $(seq 1 60); do
      if nc -z 127.0.0.1 8766 2>/dev/null; then open "http://127.0.0.1:8766"; break; fi
      sleep 0.5
  done ) &
bash "$APP/Contents/Resources/run_service.sh"
echo
read -r -p "Snap stopped. Press Return to close this window..." _
