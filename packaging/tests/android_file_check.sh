#!/bin/bash
# What the tablet saved, checked from outside: the 4 stars are read by exiftool, every
# saved JPEG decodes, and the rated shot's picture is the camera's, unchanged.
# Usage: android_file_check.sh <dir with screens/ and pictures/>
set -u
D="$1"; fail=0
R="$D/screens/rated-4-stars.jpg"
if [ -f "$R" ]; then
    got="$(exiftool -s3 -XMP-xmp:Rating "$R")"
    echo "exiftool reads Rating = $got"
    [ "$got" = "4" ] || { echo "FAIL: expected 4"; fail=1; }
    exiftool -validate -warning -a "$R" | sed 's/^/  /'
else
    echo "FAIL: no rated copy"; fail=1
fi
python3 - "$D" /tmp/tg/samples/sample.jpg <<'PY' || fail=1
import sys, glob, os
from PIL import Image
d, sample = sys.argv[1], sys.argv[2]
files = glob.glob(os.path.join(d, "pictures", "**", "*.*"), recursive=True)
bad = 0
for f in files:
    try:
        Image.open(f).load()
    except Exception as e:
        bad += 1; print("FAIL: doesn't decode:", os.path.basename(f), e)
print(f"{len(files)} saved shots, {bad} broken; session folders: {len(glob.glob(os.path.join(d, 'pictures', '*')))}")
r = os.path.join(d, "screens", "rated-4-stars.jpg")
if os.path.exists(r):
    same = Image.open(r).tobytes() == Image.open(sample).tobytes()
    print("rated shot's picture data identical to the camera's:", same)
    if not same: bad += 1
sys.exit(1 if bad or not files else 0)
PY
exit $fail
