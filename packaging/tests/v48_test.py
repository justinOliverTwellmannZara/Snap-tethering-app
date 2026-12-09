"""4.8 checks: SAVE TO (card / computer / both), no card in the camera,
RAW-only shooting, side panels not covering the top/bottom bars, timing in the
top bar. Real service + fake camera + headless Chromium.
Usage: python3 v48_test.py <screenshot dir>"""
import os
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/v48"); OUT.mkdir(parents=True, exist_ok=True)
HERE = Path(__file__).resolve().parent
CAM = Path("/tmp/fakecam"); DEST = Path("/tmp/fakedest")
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def run(label, extra_env, body):
    print(f"\n== {label}")
    subprocess.run(["rm", "-rf", str(CAM), str(DEST)]); CAM.mkdir(parents=True)
    env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST),
               CAMERATETHER_EXIFTOOL=os.environ.get("TEST_EXIFTOOL", "exiftool"),
               PYTHONPATH=os.environ.get("TEST_PYTHONPATH", ""),
               FAKE_WRITE_MS="200", FAKE_XFER_MS="80", FAKE_BUSY_MS="100", FAKE_HOLD="1", FAKE_RAW_IDLE="0.5",
               FAKE_JPEG_FILE="/tmp/small_basic.jpg", **extra_env)
    log_path = f"/tmp/v48_{label.split()[0]}.log"
    svc = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                           stdout=open(log_path, "w"), stderr=subprocess.STDOUT)
    try:
        time.sleep(3)
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1440, "height": 900})
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.goto("http://127.0.0.1:8766/")
            page.wait_for_function("cameraConnected === true", timeout=20000)
            body(page)
            check(not errs, f"no JS errors ({errs})")
            b.close()
    finally:
        svc.terminate()
        try:
            svc.wait(15)
        except Exception:
            svc.kill()
    return open(log_path).read()


def shoot(page, how="app", wait_jpeg=True):
    n = page.evaluate("[...galleryItems.values()].filter(i => i.hasJpeg).length")
    if how == "app":
        page.keyboard.press("Space")
    else:
        (CAM / "shoot").touch()
    if wait_jpeg:
        page.wait_for_function(f"[...galleryItems.values()].filter(i => i.hasJpeg).length > {n}", timeout=20000)


def set_dest(page, mode):
    page.locator("#bottom-panel").evaluate("el => el.classList.add('open')")
    page.locator(f"#dest-group button[data-dest={mode}]").click()
    page.wait_for_function(f"destination === '{mode}'", timeout=5000)
    time.sleep(0.6)


def session_files():
    folders = [d for d in DEST.iterdir() if d.is_dir()] if DEST.exists() else []
    return sorted(p.name for d in folders for p in d.iterdir())


# ---------------------------------------------------------------- 1. layout + timing
def layout(page):
    shoot(page)
    time.sleep(1.2)
    t = page.evaluate("document.getElementById('timing-text').textContent")
    check("transfer" in t and "prepare" in t and "whole file" not in t and "in pieces" not in t,
          f"timing is in the top bar, without the download method ({t!r})")
    cs = page.evaluate("captureState.textContent")
    check("camera steps" not in cs and "transfer" not in cs, f"nothing about timing over the photo ({cs!r})")
    # left panel out: top + bottom bars move aside, their buttons stay visible
    for el in ("#top-panel", "#bottom-panel"):
        page.locator(el).evaluate("el => el.classList.add('open')")
    page.evaluate("openPanel(panels.left)")
    time.sleep(0.5)
    g = page.evaluate("""(() => {
        const L = document.getElementById('left-panel').getBoundingClientRect();
        const r = (s) => document.querySelector(s).getBoundingClientRect();
        return {left: L.right, top: r('#top-panel').left, bottom: r('#bottom-panel').left,
                status: r('#status-dot').left, shoot: r('#shoot-btn').left, hud: r('#hud').left};
    })()""")
    check(g["top"] >= g["left"] - 1 and g["bottom"] >= g["left"] - 1 and g["status"] > g["left"] and g["shoot"] > g["left"],
          f"settings panel out: top/bottom bars start beside it, not under it ({g})")
    page.screenshot(path=str(OUT / "left_panel_bars.png"))
    page.evaluate("panels.left.hover=false; closePanel(panels.left)")
    time.sleep(0.4)
    check(page.evaluate("document.getElementById('top-panel').getBoundingClientRect().left") < 2,
          "settings panel in: bars go back to full width")
    # right filmstrip panel out: top bar ends before it
    page.locator("#strip-side-btn").click()
    time.sleep(0.6)
    g2 = page.evaluate("""(() => ({strip: document.getElementById('right-panel').getBoundingClientRect().left,
        topRight: document.getElementById('top-panel').getBoundingClientRect().right,
        quit: document.getElementById('quit-btn').getBoundingClientRect().right,
        bottomRight: document.getElementById('bottom-panel').getBoundingClientRect().right}))()""")
    check(g2["topRight"] <= g2["strip"] + 1 and g2["quit"] <= g2["strip"] and g2["bottomRight"] <= g2["strip"] + 1,
          f"filmstrip panel out: top/bottom bars end before it, QUIT still visible ({g2})")
    page.screenshot(path=str(OUT / "right_panel_bars.png"))
    page.locator("#strip-side-btn").click()


log = run("layout", {}, layout)


# ---------------------------------------------------------------- 2. SAVE TO CARD / BOTH
def card_both(page):
    set_dest(page, "card")
    shoot(page)
    time.sleep(2.5)
    f = session_files()
    check(any(x.endswith(".JPG") for x in f) and not any(x.endswith(".NEF") for x in f),
          f"CARD: JPEG kept for viewing, RAW stays on the card ({f})")
    set_dest(page, "both")
    shoot(page)
    page.wait_for_function("[...galleryItems.values()].some(i => i.hasRaw)", timeout=20000)
    f = session_files()
    check(sum(x.endswith(".NEF") for x in f) == 1, f"BOTH: RAW copied too ({f})")


log = run("card-both", {}, card_both)


# ---------------------------------------------------------------- 3. SAVE TO COMPUTER, no card
def computer(page):
    set_dest(page, "computer")
    cfg = (CAM / "config_log.txt").read_text()
    check("SET recordingmedia=SDRAM" in cfg, "COMPUTER: camera set to record to its memory")
    shoot(page, "app")
    shoot(page, "camera")
    page.wait_for_function("[...galleryItems.values()].filter(i => i.hasRaw).length >= 2", timeout=20000)
    time.sleep(0.8)
    names = page.evaluate("getFilteredSortedItems().map(i => i.baseName)")
    f = session_files()
    check(names == ["CT_0001", "CT_0002"], f"COMPUTER: shots get paired names ({names})")
    check(f == ["CT_0001.JPG", "CT_0001.NEF", "CT_0002.JPG", "CT_0002.NEF"], f"COMPUTER: JPEG + RAW saved ({f})")
    cfg = (CAM / "config_log.txt").read_text()
    check("0x9207,0xffffffff,0x1" in cfg, "COMPUTER: app shots fired into the camera's memory")
    check("DELETE /store" not in cfg, "COMPUTER: nothing deleted on the camera (only libgphoto2's cached copies freed)")
    check("NOCARD" not in cfg, "COMPUTER: camera shutter works with no card")
    page.wait_for_function("document.getElementById('timing-text').textContent.includes('prepare')", timeout=5000)
    page.screenshot(path=str(OUT / "computer_no_card.png"))
    # back to CARD with no card: the camera refuses -- say so, don't crash
    set_dest(page, "card")
    n = page.evaluate("galleryItems.size")
    page.keyboard.press("Space")
    page.wait_for_function("lastError.textContent.length > 0", timeout=10000)
    check(page.evaluate("galleryItems.size") == n, f"CARD with no card: error shown ({page.evaluate('lastError.textContent')!r})")


log = run("computer-nocard", {"FAKE_NO_CARD": "1"}, computer)
check("Traceback" not in log, "COMPUTER/no card: no errors in the service log")


# ---------------------------------------------------------------- 4. RAW only
def raw_only(page):
    set_dest(page, "both")
    t0 = time.time()
    shoot(page, "camera")
    first = time.time() - t0
    for _ in range(3):
        shoot(page, "app")
        time.sleep(0.3)
    time.sleep(1.0)
    items = page.evaluate("getFilteredSortedItems().map(i => [i.baseName, i.hasJpeg, i.hasRaw, i.previewFromRaw])")
    check(len(items) == 4 and all(j and r and pr for _, j, r, pr in items),
          f"RAW only: every shot shown from the camera JPEG inside the RAW, RAW saved ({items})")
    f = session_files()
    check(all(x.endswith(".NEF") for x in f) and len(f) == 4, f"RAW only: only the RAW files in the session folder ({f})")
    shown = page.evaluate("view.captureId === getFilteredSortedItems().slice(-1)[0].captureId")
    check(shown, "RAW only: view ends on the last shot")
    # portrait (every 3rd fake shot) comes out upright
    dims = page.evaluate("getFilteredSortedItems().map(i => i.baseName)")
    page.evaluate("showShot(getFilteredSortedItems()[2].captureId)")
    page.wait_for_function("view.low.captureId === getFilteredSortedItems()[2].captureId", timeout=10000)
    w, h = page.evaluate("[view.low.w, view.low.h]")
    check(h > w, f"RAW only: portrait shot shown upright ({dims[2]}: {w}x{h})")
    page.screenshot(path=str(OUT / "raw_only.png"))
    # focus point comes from the RAW
    page.keyboard.press("KeyC")
    page.wait_for_function("focusCheck.data && focusCheck.dataFor === view.captureId", timeout=15000)
    check(page.evaluate("focusCheck.data.found"), "RAW only: focus point read from the RAW")
    # RAW VIEW still decodes the real RAW
    page.keyboard.press("KeyC")
    page.keyboard.press("KeyR")
    page.wait_for_function("rawView && view.low.url && view.low.url.includes('raw=1') && view.low.captureId === view.captureId", timeout=20000)
    check(page.evaluate("srcBadge.textContent") == "RAW", "RAW only: RAW VIEW still decodes the RAW")
    page.keyboard.press("KeyR")
    # CARD + RAW only: preview shown, RAW not kept
    set_dest(page, "card")
    shoot(page, "app")
    time.sleep(1.0)
    f2 = session_files()
    check(len(f2) == 4, f"RAW only + CARD: shot shown, RAW left on the card ({f2})")
    return first


log = run("raw-only", {"FAKE_RAW_ONLY": "1"}, raw_only)
check("Traceback" not in log, "RAW only: no errors in the service log")
timing = [l.split("SHOT TIMING ")[1].strip() for l in log.splitlines() if "SHOT TIMING" in l]
print("   ", *timing[:3], sep="\n    ")

print("\nFAILURES:" if failures else "\nALL CHECKS PASSED", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
