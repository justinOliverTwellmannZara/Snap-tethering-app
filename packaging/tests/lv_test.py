"""4.9 live view checks: real service + fake camera (modelled on libgphoto2's
Nikon live view: starting it sets RecordingMedia=SDRAM and PC mode; a shot
interrupts it and it is restarted) + headless Chromium.
Usage: python3 lv_test.py [screenshot dir]"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/lvshots"); OUT.mkdir(parents=True, exist_ok=True)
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
               FAKE_HAS_SETTINGS="1", **extra_env)
    env.pop("FAKE_JPEG_FILE", None)
    log_path = f"/tmp/lv_{label.split()[0]}.log"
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
    log = open(log_path).read()
    check("Traceback" not in log, "no errors in the service log")
    return log


def cfg():
    return (CAM / "config_log.txt").read_text()


def shown(page):
    return page.evaluate("[...galleryItems.values()].filter(i => i.hasJpeg).length")


def set_dest(page, m):
    page.locator("#bottom-panel").evaluate("el => el.classList.add('open')")
    page.locator(f"#dest-group button[data-dest={m}]").click()
    page.wait_for_function(f"destination === '{m}'", timeout=5000)
    time.sleep(0.6)


def lv_running(page, timeout=10000):
    page.wait_for_function("lv.on && lv.seq > 3 && !document.getElementById('lv-img').classList.contains('x')",
                           timeout=timeout)


def files():
    return sorted(f.name for d in DEST.iterdir() for f in d.iterdir()) if DEST.exists() else []


# ---------------------------------------------------------------- 1. BOTH, with a card
def both(page):
    set_dest(page, "both")
    page.keyboard.press("KeyL")
    lv_running(page)
    time.sleep(2.0)
    fps = page.evaluate("lv.shown.length / 2")
    check(fps >= 10, f"live picture arriving ({fps:.0f} fps in the window)")
    check(page.evaluate("lv.showing && !document.getElementById('liveview').classList.contains('hidden')"),
          "live view fills the photo area")
    c = cfg()
    start = c.index("LV START")
    check("SET recordingmedia=Card" in c[start:], "after live view starts, recording is put back to the card")
    page.screenshot(path=str(OUT / "lv_on.png"))

    # zoom (camera side)
    page.wait_for_function("lv.zoomChoices && lv.zoomChoices.length === 5", timeout=5000)
    labels = page.evaluate("[...document.querySelectorAll('#lv-zoom button')].map(b => b.textContent)")
    check(labels == ["FIT", "25%", "50%", "100%", "200%"], f"zoom shows only FIT 25% 50% 100% 200% ({labels})")
    page.locator("#lv-zoom button", has_text="100%").click()
    time.sleep(0.5)
    check("SET liveviewimagezoomratio=100%" in cfg(), "zoom buttons set the camera's live view zoom")
    page.keyboard.press("KeyZ"); time.sleep(0.4)
    check("SET liveviewimagezoomratio=200%" in cfg(), "Z steps the zoom")
    page.locator("#lv-zoom button", has_text="FIT").click(); time.sleep(0.3)

    # autofocus
    page.keyboard.press("KeyA")
    page.wait_for_function("document.getElementById('lv-af-btn').textContent === 'AF ✓'", timeout=5000)
    check("AFDRIVE" in cfg(), "A = autofocus on the camera")

    # focus point: shown where the camera says, moved by a click
    page.wait_for_function("lv.focus && !document.getElementById('lv-af').classList.contains('hidden')", timeout=5000)

    def box_centre():
        return page.evaluate("""(() => { const b = document.getElementById('lv-af').getBoundingClientRect();
            return [b.left + b.width / 2, b.top + b.height / 2, b.width, b.height]; })()""")

    def pic_point(fx, fy):
        return page.evaluate(f"(() => {{ const r = lvPicRect(); return [r.left + {fx} * r.width, r.top + {fy} * r.height]; }})()")
    cx, cy, bw, bh = box_centre()
    px, py = pic_point(0.5, 0.5)
    check(abs(cx - px) < 3 and abs(cy - py) < 3, f"focus box drawn at the camera's focus point (centre: {cx:.0f},{cy:.0f} vs {px:.0f},{py:.0f})")
    check(bw > 20 and bh > 20, f"focus box has the camera's size ({bw:.0f}x{bh:.0f})")
    tx, ty = pic_point(0.25, 0.7)
    page.mouse.click(tx, ty)
    page.wait_for_function("lv.pendingAf === null && lv.focus && Math.abs(lv.focus.x - 0.25 * lv.focus.W) < 5", timeout=5000)
    def last_area():
        m = re.findall(r"AFAREA (\d+)x(\d+)", cfg())
        return (int(m[-1][0]), int(m[-1][1])) if m else (None, None)

    def near(a, want):  # within 0.2% of the camera's coordinate range (a screen pixel is ~0.1%)
        return a[0] is not None and abs(a[0] - want[0]) <= 15 and abs(a[1] - want[1]) <= 10
    check(near(last_area(), (1840, 3438)), f"a click moves the camera's focus point there ({last_area()} of 7360x4912)")
    time.sleep(0.4)
    cx, cy, *_ = box_centre()
    check(abs(cx - tx) < 3 and abs(cy - ty) < 3, "and the box follows (from the camera's own report)")
    page.screenshot(path=str(OUT / "lv_focus_moved.png"))
    n_af = cfg().count("AFDRIVE")
    page.locator("#lv-afclick-btn").click()
    page.mouse.click(*pic_point(0.8, 0.2))
    page.wait_for_function("document.getElementById('lv-af-btn').textContent === 'AF ✓'", timeout=5000)
    check(cfg().count("AFDRIVE") == n_af + 1 and near(last_area(), (5888, 982)), f"AF ON CLICK: moves the point and focuses ({last_area()})")
    page.wait_for_function("document.getElementById('lv-af').classList.contains('focused')", timeout=3000)
    page.screenshot(path=str(OUT / "lv_focus_af.png"))
    page.locator("#lv-afclick-btn").click()
    page.mouse.click(*pic_point(0.995, 0.995))
    time.sleep(0.6)
    check("AFAREA 7176x4667" in cfg(), "a click at the very edge keeps the whole box on the picture")
    page.locator("#lv-zoom button", has_text="100%").click(); time.sleep(0.4)
    check(page.evaluate("document.getElementById('lv-af').classList.contains('hidden')"), "zoomed in: no box (the picture is a crop)")
    page.locator("#lv-zoom button", has_text="FIT").click(); time.sleep(0.4)

    # grid
    page.keyboard.press("KeyG"); time.sleep(0.2)
    check(page.evaluate("!document.getElementById('lv-grid').classList.contains('hidden')"), "G shows the grid")
    page.screenshot(path=str(OUT / "lv_grid.png"))
    page.keyboard.press("KeyG")

    # shooting during live view: app + camera shutter
    seq0 = page.evaluate("lv.seq")
    for how in ("app", "app", "camera", "app", "camera"):
        if how == "app":
            page.keyboard.press("Space")
        else:
            (CAM / "shoot").touch()
        time.sleep(0.9)
    page.wait_for_function("[...galleryItems.values()].filter(i => i.hasJpeg).length >= 5", timeout=20000)
    time.sleep(2.0)
    check(page.evaluate("lv.seq") > seq0 + 20, f"live view keeps going through shots ({seq0} -> {page.evaluate('lv.seq')})")
    check(page.evaluate("lv.showing"), "the new shots don't take over the screen")
    check(page.evaluate("!document.getElementById('lv-last').classList.contains('hidden')"),
          "the latest shot is shown small in the corner")
    c = cfg()
    print(f"   live view restarts: {c.count('LV START')}")
    page.screenshot(path=str(OUT / "lv_shots.png"))

    # look at a shot, then back
    page.locator("#lv-last").click(); time.sleep(0.4)
    check(not page.evaluate("lv.showing") and page.evaluate(
        "!document.getElementById('lv-back-btn').classList.contains('hidden')"),
        "clicking it shows the shot, with BACK TO LIVE VIEW")
    page.screenshot(path=str(OUT / "lv_back.png"))
    page.keyboard.press("KeyL"); time.sleep(0.3)
    check(page.evaluate("lv.showing"), "L goes back to the live picture")

    # off
    page.keyboard.press("KeyL")
    page.wait_for_function("!lv.on", timeout=5000)
    time.sleep(1.5)
    c = cfg()
    end = c.rindex("LV END")
    check("SET recordingmedia=Card" in c[c.rindex("LV START"):], "recording still on the card")
    check("SET controlmode=0" in c[end:], "after live view, control goes back to the camera (its Play button works)")
    f = files()
    nefs = [x for x in f if x.endswith(".NEF")]; jpgs = [x for x in f if x.endswith(".JPG")]
    check(len(jpgs) == 5 and len(nefs) == 5, f"all 5 shots saved, JPEG + RAW ({len(jpgs)} + {len(nefs)})")
    check(not any(x.startswith("CT_") for x in f), "every shot went to the card as SAVE TO BOTH says (none into the camera's memory)")
    print("   files:", f)


log = run("both-card", {}, both)


# ---------------------------------------------------------------- 2. COMPUTER, no card
def computer(page):
    set_dest(page, "computer")
    page.keyboard.press("KeyL")
    lv_running(page)
    for how in ("app", "camera", "app", "app", "camera", "app"):
        if how == "app":
            page.keyboard.press("Space")
        else:
            (CAM / "shoot").touch()
        time.sleep(0.5)
    page.wait_for_function("[...galleryItems.values()].filter(i => i.hasJpeg).length >= 6", timeout=20000)
    time.sleep(1.5)
    check(page.evaluate("lv.on && lv.showing && lv.lastFrameAt > performance.now() - 1500"), "live view still running")
    page.locator("#lv-off-btn").click()
    page.wait_for_function("!lv.on", timeout=5000)
    time.sleep(1.5)
    f = files()
    check(f == [f"CT_000{i}.{e}" for i in range(1, 7) for e in ("JPG", "NEF")], f"all 6 shots to the computer ({f})")


log = run("computer-nocard", {"FAKE_NO_CARD": "1"}, computer)


# ---------------------------------------------------------------- 3. live view refused by the camera
def refused(page):
    import re
    page.evaluate("1")
    (CAM / "lvblock").touch()
    page.keyboard.press("KeyL")
    page.wait_for_function("!lv.on", timeout=15000)
    msg = page.evaluate("document.getElementById('last-error').textContent + ' ' + document.getElementById('capture-state').textContent")
    check("Live view didn't start" in msg, f"a camera that won't start live view: explained, turned off ({msg[:90]!r})")
    page.screenshot(path=str(OUT / "lv_refused.png"))


log = run("refused", {"FAKE_LV_REFUSE": "1"}, refused)


# ---------------------------------------------------------------- 4. no frame header available
def noheader(page):
    page.keyboard.press("KeyL")
    lv_running(page)
    page.wait_for_function("lv.focusSupport === false", timeout=8000)
    time.sleep(0.5)
    check(page.evaluate("document.getElementById('lv-af').classList.contains('hidden')"), "no box without the camera's report")
    r = page.evaluate("(() => { const r = lvPicRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    page.mouse.click(*r); time.sleep(0.4)
    msg = page.evaluate("document.getElementById('capture-state').textContent")
    check("can't be moved by clicking" in msg and "AFAREA" not in cfg(), f"clicking then explains, sends nothing ({msg[:60]!r})")
    page.keyboard.press("KeyA")
    page.wait_for_function("document.getElementById('lv-af-btn').textContent === 'AF ✓'", timeout=5000)
    check(True, "AF still works")


log = run("noheader", {"FAKE_RAW_LV": "0"}, noheader)

print("\nFAILURES:" if failures else "\nALL CHECKS PASSED", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
