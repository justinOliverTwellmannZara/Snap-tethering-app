"""The reported 4.8.2 freeze: COMPUTER bursts, then BOTH / CARD slow shots, then COMPUTER again.\n(was: SAVE TO COMPUTER, no card, rapid fire: every shot must arrive, as the right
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
env = dict(os.environ, HOME=tempfile.mkdtemp(), FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST), 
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
        def shoot(n, gap):
            for i in range(n):
                while (CAM / "shoot").exists():
                    time.sleep(0.01)
                (CAM / "shoot").touch(); time.sleep(gap)
        def shown():
            return page.evaluate("[...galleryItems.values()].filter(i => i.hasJpeg).length")
        def mode(m):
            page.locator(f"#dest-group button[data-dest={m}]").click()
            page.wait_for_function(f"destination === '{m}'", timeout=5000); time.sleep(0.8)
        def wait_for(n, secs=60):
            end = time.time() + secs
            while time.time() < end and shown() < n:
                time.sleep(0.3)
            return shown()
        mode("computer")
        shoot(3, 1.2); shoot(6, 0.18); shoot(6, 0.18)
        check(wait_for(15) == 15, f"COMPUTER: 3 slow + 2 bursts of 6 all shown ({shown()})")
        mode("both"); shoot(4, 1.0)
        check(wait_for(19) == 19, f"then BOTH: 4 slow shots shown ({shown()})")
        mode("card"); shoot(4, 1.0)
        check(wait_for(23) == 23, f"then CARD: 4 slow shots shown ({shown()})")
        mode("computer"); shoot(6, 0.18)
        check(wait_for(29) == 29, f"back to COMPUTER: a burst of 6 shown ({shown()})")
        check(not errs, f"no JS errors {errs}")
        b.close()
finally:
    svc.terminate()
    try:
        svc.wait(20)
    except Exception:
        svc.kill()
rl = open("/tmp/rapid.log").read()
check("Traceback" not in rl, "no errors in the service log")
check("is no longer available" not in rl, "nothing lost from the camera's memory")
print("\nFAILURES:" if failures else "\nALL CHECKS PASSED", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
