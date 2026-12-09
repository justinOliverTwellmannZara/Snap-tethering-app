"""SAVE TO COMPUTER, no card, rapid fire: every shot must arrive, as the right
file, paired with its partner. Camera memory modelled on Nikon + libgphoto2
(see fake_gphoto2: one front image, stale file details, freed on download).
Usage: python3 rapidfire_test.py [shots] [--raw-only]"""
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

N = int(next((a for a in sys.argv[1:] if a.isdigit()), "50"))
RAW_ONLY = "--raw-only" in sys.argv
MODE = "both" if "--both" in sys.argv else "computer"
BURST = "--burst" in sys.argv   # the reported case: slow shots, then 5-6 fps bursts
LEGACY = "--legacy-cache" in sys.argv  # libgphoto2 cache setting not available
HERE = Path(__file__).resolve().parent
CAM = Path("/tmp/fakecam"); DEST = Path("/tmp/fakedest")
subprocess.run(["rm", "-rf", str(CAM), str(DEST)]); CAM.mkdir(parents=True)
env = dict(os.environ, HOME=tempfile.mkdtemp(), FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST), **({"FAKE_NO_CARD": "1"} if MODE == "computer" else {}),
           CAMERATETHER_EXIFTOOL=os.environ.get("TEST_EXIFTOOL", "exiftool"), PYTHONPATH=os.environ.get("TEST_PYTHONPATH", ""),
           FAKE_WRITE_MS="250", FAKE_XFER_MS="100", FAKE_BUSY_MS="100", FAKE_NEF_MB="38", FAKE_SDRAM_SLOTS="16",
           FAKE_JPEG_FILE="", **({} if LEGACY else {"FAKE_HAS_SETTINGS": "1"}),
           **({"FAKE_MEM_FAIL_EVERY": os.environ["MEM_FAIL"]} if os.environ.get("MEM_FAIL") else {}), **({"FAKE_RAW_ONLY": "1"} if RAW_ONLY else {}))
env.pop("FAKE_JPEG_FILE")
log = open("/tmp/rapid.log", "w")
svc = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env, stdout=log, stderr=log)
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


try:
    time.sleep(3)
    with sync_playwright() as p:
        b = p.chromium.launch(); page = b.new_page(viewport={"width": 1440, "height": 900})
        errs = []; page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto("http://127.0.0.1:8766/"); page.wait_for_function("cameraConnected === true", timeout=20000)
        page.locator("#bottom-panel").evaluate("el => el.classList.add('open')")
        page.locator(f"#dest-group button[data-dest={MODE}]").click()
        page.wait_for_function(f"destination === '{MODE}'", timeout=5000); time.sleep(0.8)
        t0 = time.time()
        if BURST:  # 3 slow shots, then bursts of 6 at ~5.5 fps from the camera's shutter
            gaps = [1.2, 1.2, 1.2] + ([0.18] * 5 + [1.5]) * N
            for i in range(N):
                shooter = CAM / "shoot"
                while shooter.exists():  # the watcher takes one at a time
                    time.sleep(0.01)
                shooter.touch()
                time.sleep(gaps[i])
        else:
          for i in range(N):  # ~2.5 shots/s, mixing app and camera shutter
            if i % 3 == 2:
                (CAM / "shoot").touch()
            else:
                page.keyboard.press("Space")
            time.sleep(0.4)
        print(f"   fired {N} shots in {time.time() - t0:.1f}s")
        want = N if RAW_ONLY else 2 * N
        deadline = time.time() + 180
        while time.time() < deadline:
            got = sum(1 for d in DEST.iterdir() for f in d.iterdir()) if DEST.exists() else 0
            if got >= want and page.evaluate("document.getElementById('transfer-status').textContent") == "":
                break
            time.sleep(1)
        time.sleep(2)
        print("   transfer status:", repr(page.evaluate("document.getElementById('transfer-status').textContent")))
        shown = page.evaluate("[...galleryItems.values()].filter(i => i.hasJpeg).length")
        check(shown == N, f"all {N} shots in the filmstrip ({shown})")
        check(not errs, f"no JS errors {errs}")
        b.close()
finally:
    svc.terminate()
    try:
        svc.wait(20)
    except Exception:
        svc.kill()

files = sorted(f for d in DEST.iterdir() for f in d.iterdir()) if DEST.exists() else []
mark = re.compile(rb"#SHOT(\d{5})#")
shots, bad = {}, []
for f in files:
    data = f.read_bytes()
    m = mark.search(data[-20:])
    kind = "JPG" if data[:2] == b"\xff\xd8" else ("NEF" if data[:2] in (b"II", b"MM") else "?")
    if not m or f.suffix.upper().lstrip(".") != kind:
        bad.append(f"{f.name} (content {kind}, marker {m.group(1).decode() if m else None})")
        continue
    shots.setdefault(f.stem, {})[kind] = int(m.group(1))
want_kinds = {"NEF"} if RAW_ONLY else {"JPG", "NEF"}
complete = [s for s, k in shots.items() if set(k) == want_kinds and len(set(k.values())) == 1]
numbers = sorted(next(iter(shots[s].values())) for s in complete)
check(not bad, f"every file's content matches its name ({bad[:5]})")
check(len(complete) == N, f"{N} complete shots, JPEG and RAW of the same shot together ({len(complete)})")
check(numbers == list(range(100, 100 + N)), f"every shot 100..{99 + N} present exactly once "
      f"(missing {sorted(set(range(100, 100 + N)) - set(numbers))[:10]})")
rl = open("/tmp/rapid.log").read()
check("Traceback" not in rl, "no errors in the service log")
cfg = (CAM / "config_log.txt").read_text()
print(f"   camera buffer was full {cfg.count('BUFFERFULL')} time(s); mismatched downloads: {cfg.count('MISMATCH')}")
print("\nFAILURES:" if failures else "\nALL CHECKS PASSED", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
