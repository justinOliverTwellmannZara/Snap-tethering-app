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
N="$D/screens/rated-3-stars.nef"
if [ -f "$N" ]; then
    got="$(exiftool -s3 -XMP-xmp:Rating "$N")"
    echo "exiftool reads the RAW's Rating = $got"
    [ "$got" = "3" ] || { echo "FAIL: expected 3 in the RAW"; fail=1; }
    exiftool -validate -warning -a "$N" | sed 's/^/  /'
fi
python3 - "$D" /tmp/tg/samples/sample.jpg <<'PY' || fail=1
import sys, glob, os, io, struct
from PIL import Image

def nef_jpeg(b):
    """The largest JPEG inside a NEF (TIFF), as cameras put it there."""
    e = "<" if b[:2] == b"II" else ">"
    todo, seen, best = [struct.unpack(e + "I", b[4:8])[0]], set(), None
    while todo:
        o = todo.pop()
        if o in seen or o + 2 > len(b): continue
        seen.add(o)
        n = struct.unpack(e + "H", b[o:o + 2])[0]
        tags = {}
        for i in range(n):
            t, ty, c, v = struct.unpack(e + "HHII", b[o + 2 + 12 * i:o + 14 + 12 * i])
            tags[t] = v
        if 0x14A in tags: todo.append(tags[0x14A])
        if 0x201 in tags and 0x202 in tags and (best is None or tags[0x202] > best[1]): best = (tags[0x201], tags[0x202])
        nxt = struct.unpack(e + "I", b[o + 2 + 12 * n:o + 6 + 12 * n])[0]
        if nxt: todo.append(nxt)
    return b[best[0]:best[0] + best[1]] if best else None
d, sample = sys.argv[1], sys.argv[2]
files = glob.glob(os.path.join(d, "pictures", "**", "*.*"), recursive=True)
bad = 0
for f in files:
    try:
        if f.upper().endswith(".NEF"):
            raw = open(f, "rb").read()
            assert raw[:4] in (b"II*\0", b"MM\0*"), "not a TIFF-based RAW"
            Image.open(io.BytesIO(nef_jpeg(raw))).load()
        else:
            Image.open(f).load()
    except Exception as e:
        bad += 1; print("FAIL: doesn't decode:", os.path.basename(f), e)
print(f"{len(files)} saved files ({sum(f.upper().endswith('.NEF') for f in files)} RAW), {bad} broken; session folders: {len(glob.glob(os.path.join(d, 'pictures', '*')))}")
r = os.path.join(d, "screens", "rated-4-stars.jpg")
if os.path.exists(r):
    same = Image.open(r).tobytes() == Image.open(sample).tobytes()
    print("rated shot's picture data identical to the camera's:", same)
    if not same: bad += 1
sys.exit(1 if bad or not files else 0)
PY
exit $fail
