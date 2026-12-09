"""Shooting-rhythm test: real service + fake D810 + headless Chromium.

Fires the camera's own shutter in the patterns of a real shoot (steady 3 fps,
erratic fast/slow, a long pause so RAW copying starts, then shooting again
while RAWs are copying) and records, in the browser, when every shot arrives.

Reports per-shot latency (shutter -> preview on screen), "clumps" (shots that
arrive within 150 ms of the one before = a dump), arrival order, and whether the
view and the highlighted thumbnail end on the last shot.

Usage: python3 speed_test.py [label] [--app]   (--app: fire from the app's SHOOT)
"""
import json
import os
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

LABEL = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "run"
APP = "--app" in sys.argv
HERE = Path(__file__).resolve().parent
CAM = Path("/tmp/fakecam"); DEST = Path("/tmp/fakedest")
subprocess.run(["rm", "-rf", str(CAM), str(DEST)])
CAM.mkdir(parents=True)
env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST),
           CAMERATETHER_EXIFTOOL=os.environ.get("TEST_EXIFTOOL", "exiftool"),
           PYTHONPATH=os.environ.get("TEST_PYTHONPATH", ""),
           # D810-like timings: card write before the shot is announced, ~0.4 s per
           # JPEG over USB (a RAW is 4x that), the real 8 s camera-screen hold
           FAKE_WRITE_MS=os.environ.get("FAKE_WRITE_MS", "300"),
           FAKE_XFER_MS=os.environ.get("FAKE_XFER_MS", "400"),
           FAKE_BUSY_MS="150",
           FAKE_HOLD=os.environ.get("FAKE_HOLD", "8"), FAKE_RAW_IDLE="3",
           FAKE_JPEG_MB=os.environ.get("FAKE_JPEG_MB", "12"), FAKE_NEF_MB=os.environ.get("FAKE_NEF_MB", "45"))
log = open(f"/tmp/speed_{LABEL}.log", "w")
svc = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env, stdout=log, stderr=log)

random.seed(7)
# (gap before this shot in seconds) -- a photo-shoot rhythm
PATTERN = ([0.0] + [0.33] * 7          # steady 3 fps
           + [2.0] + [random.uniform(0.2, 0.7) for _ in range(5)]   # erratic
           + [0.8, 0.3, 1.5, 0.25, 0.25]  # fast / slow / fast
           + [10.0] + [0.4] * 9          # long pause (RAWs start copying), then 2.5 fps
           + [1.2, 0.3, 0.3])            # a last flurry

HOOK = """
window.__arr = [];
const _orig = handleEvent;
handleEvent = function (ev) {
  if (ev.type === 'preview_ready' || ev.type === 'file_received' && !ev.isRaw)
    window.__arr.push({t: Date.now(), type: ev.type,
                       id: ev.captureId || (ev.capture && ev.capture.captureId),
                       name: ev.capture ? ev.capture.baseName : null});
  return _orig(ev);
};
window.__shown = [];
setInterval(() => {
  const id = view.captureId;
  const last = window.__shown[window.__shown.length - 1];
  if (id && (!last || last.id !== id)) window.__shown.push({t: Date.now(), id});
}, 10);
"""

try:
    time.sleep(3)
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://127.0.0.1:8766/")
        page.wait_for_function("cameraConnected === true", timeout=25000)
        page.evaluate(HOOK)
        time.sleep(1)
        t_start = time.time()
        for gap in PATTERN:
            time.sleep(gap)
            if APP:
                page.keyboard.press("Space")
            else:
                (CAM / "shoot").touch()
        n = len(PATTERN)
        page.wait_for_function(f"[...galleryItems.values()].filter(i => i.hasJpeg).length >= {n}", timeout=120000)
        time.sleep(2.0)
        arr = page.evaluate("window.__arr")
        shown = page.evaluate("window.__shown")
        names = page.evaluate("Object.fromEntries([...galleryItems.values()].map(i => [i.captureId, i.baseName]))")
        final = page.evaluate("""({view: view.captureId, active: activeCaptureId,
            newest: getFilteredSortedItems().slice(-1)[0].captureId,
            thumbs: filmstripTrack.children.length})""")
        b.close()
finally:
    svc.terminate()
    try:
        svc.wait(15)
    except Exception:
        svc.kill()

# shot times from the fake camera's log: FIRE = shutter pressed
fire = {}
for line in (CAM / "config_log.txt").read_text().splitlines():
    t, _, rest = line.partition(" ")
    if rest.startswith("FIRE "):
        fire[rest.split()[1]] = float(t)

prev = [a for a in arr if a["type"] == "preview_ready"]
lat, order_ok, clumps = [], True, 0
last_name = None
for i, a in enumerate(prev):
    name = names.get(a["id"])
    if name in fire:
        lat.append(a["t"] / 1000 - fire[name])
    if last_name and name and name < last_name:
        order_ok = False
    last_name = name or last_name
    if i and a["t"] - prev[i - 1]["t"] < 150:
        clumps += 1
gaps = [(prev[i]["t"] - prev[i - 1]["t"]) / 1000 for i in range(1, len(prev))]
shown_names = [names.get(s["id"]) for s in shown]
backwards = sum(1 for i in range(1, len(shown_names)) if shown_names[i] and shown_names[i - 1] and shown_names[i] < shown_names[i - 1])

# What the photographer SEES: when each shot first appears in the main view.
first_shown = {}
for s in shown:
    nm = names.get(s["id"])
    if nm and nm not in first_shown:
        first_shown[nm] = s["t"] / 1000
seen = sorted(first_shown.items(), key=lambda kv: kv[1])
seen_lat = [t - fire[nm] for nm, t in seen if nm in fire]
seen_gaps = [seen[i][1] - seen[i - 1][1] for i in range(1, len(seen))]
screen = {
    "shown_on_screen": len(seen), "never_shown": len(PATTERN) - len(seen),
    "screen_latency_avg": round(statistics.mean(seen_lat), 2) if seen_lat else None,
    "screen_latency_max": round(max(seen_lat), 2) if seen_lat else None,
    "screen_clumps(<150ms)": sum(1 for g in seen_gaps if g < 0.15),
    "screen_min_gap_s": round(min(seen_gaps), 3) if seen_gaps else None,
}

res = {
    "label": LABEL, "mode": "app" if APP else "camera", "shots": len(PATTERN), "previews": len(prev),
    **screen,
    "latency_avg": round(statistics.mean(lat), 2), "latency_median": round(statistics.median(lat), 2),
    "latency_max": round(max(lat), 2),
    "clumped_arrivals(<150ms)": clumps, "longest_silence_s": round(max(gaps), 2) if gaps else None,
    "arrival_in_order": order_ok, "view_went_backwards": backwards,
    "ends_on_last_shot": final["view"] == final["newest"] and final["active"] == final["newest"],
    "js_errors": errors,
}
print(json.dumps(res, indent=1))
print("per-shot latency:", " ".join(f"{x:.1f}" for x in lat))
Path(f"/tmp/speed_{LABEL}.json").write_text(json.dumps(res))
