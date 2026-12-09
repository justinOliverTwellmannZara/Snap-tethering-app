"""Transfer safety net (4.8.1): a failed download is never dropped.
  A. files that fail a couple of times arrive anyway, all of them, in order
  B. same with SAVE TO COMPUTER and no card
  C. a file that keeps failing is listed; RETRY copies it once it's readable
  D. quitting with a file not copied: listed, and recovered at the next launch
Real service + fake camera + headless Chromium.  Usage: python3 safety_test.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
CAM = Path("/tmp/fakecam"); DEST = Path("/tmp/fakedest")
HOME = Path(tempfile.mkdtemp(prefix="cthome"))
JOURNAL = HOME / "Library" / "Application Support" / "CameraTether" / "not_yet_copied.json"
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def start(extra, fresh=True):
    if fresh:
        subprocess.run(["rm", "-rf", str(CAM), str(DEST)]); CAM.mkdir(parents=True)
    env = dict(os.environ, HOME=str(HOME), FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST),
               CAMERATETHER_EXIFTOOL=os.environ.get("TEST_EXIFTOOL", "exiftool"),
               PYTHONPATH=os.environ.get("TEST_PYTHONPATH", ""),
               FAKE_WRITE_MS="200", FAKE_XFER_MS="80", FAKE_BUSY_MS="100", FAKE_HOLD="1", FAKE_RAW_IDLE="0.5",
               FAKE_JPEG_FILE="/tmp/small_basic.jpg", FAKE_RETRY_MAX="3", **extra)
    log = open("/tmp/safety.log", "a")
    return subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env, stdout=log, stderr=log)


def stop(svc):
    svc.terminate()
    try:
        svc.wait(20)
    except Exception:
        svc.kill()


def page_for(p):
    b = p.chromium.launch()
    page = b.new_page(viewport={"width": 1440, "height": 900})
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto("http://127.0.0.1:8766/")
    page.wait_for_function("cameraConnected === true", timeout=20000)
    return b, page, errs


def files():
    return sorted(p.name for d in DEST.iterdir() if d.is_dir() for p in d.iterdir()) if DEST.exists() else []


def set_dest(page, mode):
    page.locator("#bottom-panel").evaluate("el => el.classList.add('open')")
    page.locator(f"#dest-group button[data-dest={mode}]").click()
    page.wait_for_function(f"destination === '{mode}'", timeout=5000)
    time.sleep(0.5)


def shoot_many(page, n_app, n_cam=0):
    for _ in range(n_app):
        page.keyboard.press("Space"); time.sleep(0.45)
    for _ in range(n_cam):
        (CAM / "shoot").touch(); time.sleep(0.45)


open("/tmp/safety.log", "w").close()

# ---------------------------------------------------------------- A
print("\n== A. every 2nd shot's files fail twice, then work (SAVE TO BOTH)")
svc = start({"FAKE_FAIL_EVERY": "2", "FAKE_FAIL_TIMES": "2"})
try:
    with sync_playwright() as p:
        b, page, errs = page_for(p)
        set_dest(page, "both")
        shoot_many(page, 6, 2)
        page.wait_for_function("[...galleryItems.values()].filter(i => i.hasJpeg && i.hasRaw).length >= 8", timeout=60000)
        time.sleep(1)
        f = files()
        check(sum(x.endswith(".JPG") for x in f) == 8 and sum(x.endswith(".NEF") for x in f) == 8,
              f"all 8 JPEGs and 8 RAWs copied despite failures ({len(f)} files)")
        cfg = (CAM / "config_log.txt").read_text()
        check(cfg.count("FAIL DSC_") >= 8, f"failures really happened ({cfg.count('FAIL DSC_')})")
        errs_shown = page.evaluate("lastError.textContent")
        check("transfer failed" not in errs_shown.lower(), f"no 'transfer failed' message ({errs_shown!r})")
        check(page.evaluate("document.getElementById('transfer-status').textContent") == "",
              "retry warning cleared once everything is in")
        names = page.evaluate("getFilteredSortedItems().map(i => i.baseName)")
        check(names == sorted(names) and len(names) == 8, f"filmstrip complete and in order ({names})")
        check(page.evaluate("view.captureId === getFilteredSortedItems().slice(-1)[0].captureId"),
              "view ends on the last shot")
        check(not errs, f"no JS errors {errs}")
        b.close()
finally:
    stop(svc)
log = open("/tmp/safety.log").read()
check("copied on try" in log, "log records the recoveries")

# ---------------------------------------------------------------- B
print("\n== B. SAVE TO COMPUTER, no card, libgphoto2's cache left at 2 pictures, shots fired fast")
svc = start({"FAKE_NO_CARD": "1"})  # (no FAKE_HAS_SETTINGS: the cache can't be raised)
try:
    with sync_playwright() as p:
        b, page, errs = page_for(p)
        set_dest(page, "computer")
        shoot_many(page, 8, 0)
        page.wait_for_function("[...galleryItems.values()].filter(i => i.hasJpeg && i.hasRaw).length >= 8", timeout=60000)
        time.sleep(1)
        f = files()
        check(f == [f"CT_000{i}.{e}" for i in range(1, 9) for e in ("JPG", "NEF")], f"all 8 shots, JPEG + RAW ({f})")
        check(not errs, f"no JS errors {errs}")
        b.close()
finally:
    stop(svc)

# ---------------------------------------------------------------- C
print("\n== C. two files keep failing: listed, then RETRY")
svc = start({})
(CAM / "fail_forever").write_text("DSC_0102.JPG DSC_0103.NEF")
try:
    with sync_playwright() as p:
        b, page, errs = page_for(p)
        set_dest(page, "both")
        shoot_many(page, 4)
        page.wait_for_function("document.getElementById('transfer-status').textContent.includes('2 files not copied')", timeout=90000)
        st = page.evaluate("document.getElementById('transfer-status').textContent")
        check("DSC_0102.JPG" in st and "DSC_0103.NEF" in st, f"the two files are named ({st!r})")
        check(page.evaluate("!document.getElementById('retry-btn').classList.contains('hidden')"), "RETRY button shows")
        check(JOURNAL.exists() and len(json.loads(JOURNAL.read_text())) == 2, "they're written down for later too")
        page.locator("#top-panel").evaluate("el => el.classList.add('open')")
        (CAM / "fail_forever").unlink()
        page.locator("#retry-btn").click()
        page.wait_for_function("document.getElementById('transfer-status').textContent === ''", timeout=30000)
        time.sleep(1)
        f = files()
        check("DSC_0102.JPG" in f and "DSC_0103.NEF" in f and len(f) == 8, f"RETRY copied them ({f})")
        check(page.evaluate("[...galleryItems.values()].some(i => i.baseName === 'DSC_0102' && i.hasJpeg)"),
              "the late JPEG is in the filmstrip")
        check(page.evaluate("document.getElementById('retry-btn').classList.contains('hidden')"), "RETRY button gone")
        check(not JOURNAL.exists(), "nothing left on the list")
        check(not errs, f"no JS errors {errs}")
        b.close()
finally:
    stop(svc)

# ---------------------------------------------------------------- D
print("\n== D. quit with a file not copied; next launch recovers it")
svc = start({"FAKE_PERSIST": "1"})
(CAM / "fail_forever").write_text("DSC_0101.NEF")
try:
    with sync_playwright() as p:
        b, page, errs = page_for(p)
        set_dest(page, "both")
        shoot_many(page, 2)
        page.wait_for_function("document.getElementById('transfer-status').textContent.includes('DSC_0101.NEF')", timeout=60000)
        session = page.evaluate("sessionFolder")
        page.locator("#top-panel").evaluate("el => el.classList.add('open')")
        page.locator("#quit-btn").click()
        page.locator("#confirm-ok").click()
        code = svc.wait(60)
        check(code == 0, f"quit cleanly ({code})")
        b.close()
finally:
    stop(svc)
check(JOURNAL.exists() and json.loads(JOURNAL.read_text())[0]["name"] == "DSC_0101.NEF", "listed for next time")
(CAM / "fail_forever").unlink()
svc = start({"FAKE_PERSIST": "1"}, fresh=False)
try:
    with sync_playwright() as p:
        b, page, errs = page_for(p)
        target = DEST / session / "DSC_0101.NEF"
        for _ in range(60):
            if target.exists():
                break
            time.sleep(0.5)
        check(target.exists(), f"recovered into its original session folder ({session})")
        check(not JOURNAL.exists(), "list cleared after recovery")
        b.close()
finally:
    stop(svc)

log = open("/tmp/safety.log").read()
check("Traceback" not in log, "no errors in the service log")
print("\nFAILURES:" if failures else "\nALL CHECKS PASSED", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
