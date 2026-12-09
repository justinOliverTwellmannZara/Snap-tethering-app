"""4.9.4: COPY RATED RAWS -- the RAWs of rated shots (and only those) are copied
from the card, with their stars, in any SAVE TO mode; also at new session and quit.
Usage: python3 rated_test.py [screenshot dir]"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ratedshots"); OUT.mkdir(parents=True, exist_ok=True)
HERE = Path(__file__).resolve().parent
CAM = Path("/tmp/fakecam"); DEST = Path("/tmp/fakedest")
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def files():
    out = {}
    if DEST.exists():
        for d in DEST.iterdir():
            for f in d.iterdir():
                out.setdefault(d.name, []).append(f.name)
    return {k: sorted(v) for k, v in out.items()}


def all_files():
    return sorted(n for v in files().values() for n in v)


def xmp_rating(name):
    for d in DEST.iterdir():
        p = d / name
        if p.exists():
            m = re.search(r"<xmp:Rating>(\d)</xmp:Rating>", p.read_text())
            return int(m.group(1)) if m else None
    return None


def start(extra):
    subprocess.run(["rm", "-rf", str(CAM), str(DEST)]); CAM.mkdir(parents=True)
    env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST),
               CAMERATETHER_EXIFTOOL=os.environ.get("TEST_EXIFTOOL", "exiftool"),
               PYTHONPATH=os.environ.get("TEST_PYTHONPATH", ""),
               FAKE_WRITE_MS="150", FAKE_XFER_MS="60", FAKE_BUSY_MS="80", FAKE_HOLD="1", FAKE_RAW_IDLE="0.5",
               FAKE_HAS_SETTINGS="1", FAKE_NEF_MB="20")
    env.pop("FAKE_JPEG_FILE", None)
    env.update(extra)
    return subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                            stdout=open("/tmp/rated.log", "w"), stderr=subprocess.STDOUT)


def ids(page):
    return page.evaluate("getFilteredSortedItems().map(i => [i.baseName, i.captureId])")


def rate(page, base, n):
    cid = dict(ids(page))[base]
    page.evaluate(f"sendRating('{cid}', {n})")
    time.sleep(0.3)


def button_text(page):
    return page.evaluate("document.getElementById('rated-copy-btn').textContent")


svc = start({})
try:
    time.sleep(3)
    with sync_playwright() as p:
        b = p.chromium.launch(); page = b.new_page(viewport={"width": 1440, "height": 900})
        errs = []; page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto("http://127.0.0.1:8766/"); page.wait_for_function("cameraConnected === true", timeout=20000)
        page.locator("#bottom-panel").evaluate("el => el.classList.add('open')")
        page.locator("#dest-group button[data-dest=card]").click()
        page.wait_for_function("destination === 'card'", timeout=5000); time.sleep(0.6)

        print("\n== SAVE TO CARD: shoot 6, rate 2 (+1 rated then cleared), press the button")
        for i in range(6):
            page.keyboard.press("Space"); time.sleep(0.8)
        page.wait_for_function("[...galleryItems.values()].filter(i => i.hasJpeg).length >= 6", timeout=20000)
        time.sleep(1.5)
        check(not any(n.endswith(".NEF") for n in all_files()), "SAVE TO CARD: no RAWs copied by themselves")
        rate(page, "DSC_0101", 2); rate(page, "DSC_0103", 3); rate(page, "DSC_0104", 1); rate(page, "DSC_0104", 0)
        time.sleep(0.5)
        check(button_text(page) == "COPY RATED RAWS (2)", f"button counts the rated RAWs on the card ({button_text(page)!r})")
        page.screenshot(path=str(OUT / "rated_button.png"))
        t0 = time.time()
        page.locator("#rated-copy-btn").click()
        page.wait_for_function("document.getElementById('capture-state').textContent.startsWith('Rated RAWs copied')", timeout=30000)
        print(f"   copied in {time.time() - t0:.1f}s")
        f = all_files()
        nefs = [n for n in f if n.endswith(".NEF")]
        check(nefs == ["DSC_0101.NEF", "DSC_0103.NEF"], f"only the rated RAWs copied ({nefs})")
        check(xmp_rating("DSC_0101.xmp") == 2 and xmp_rating("DSC_0103.xmp") == 3, "with their stars (.xmp next to them)")
        check(page.evaluate("[...galleryItems.values()].filter(i => i.hasRaw).map(i => i.baseName).sort().join()") == "DSC_0101,DSC_0103",
              "the filmstrip knows they have their RAW now")
        check(button_text(page) == "COPY RATED RAWS", f"button back to no count ({button_text(page)!r})")
        page.locator("#rated-copy-btn").click(); time.sleep(0.6)
        check("nothing to copy" in page.evaluate("document.getElementById('capture-state').textContent"), "pressing again: nothing to copy")
        rate(page, "DSC_0103", 4); time.sleep(0.4)
        check(xmp_rating("DSC_0103.xmp") == 4, "re-rating a copied shot updates its stars")

        print("\n== BOTH: a rated shot's RAW still waiting goes first")
        page.locator("#dest-group button[data-dest=both]").click()
        page.wait_for_function("destination === 'both'", timeout=5000); time.sleep(0.6)
        rate(page, "DSC_0105", 2)
        page.locator("#rated-copy-btn").click()
        page.wait_for_function("document.getElementById('capture-state').textContent.startsWith('Rated RAWs copied')", timeout=30000)
        check("DSC_0105.NEF" in all_files() and xmp_rating("DSC_0105.xmp") == 2, "works in BOTH too")

        print("\n== back to CARD; new session copies the rated ones it clears")
        page.locator("#dest-group button[data-dest=card]").click()
        page.wait_for_function("destination === 'card'", timeout=5000); time.sleep(0.6)
        page.keyboard.press("Space"); time.sleep(1.5)
        page.wait_for_function("[...galleryItems.values()].filter(i => i.hasJpeg).length >= 7", timeout=20000)
        rate(page, "DSC_0106", 3)
        before = files()
        page.evaluate("send({type: 'new_session'})")
        time.sleep(4)
        old_folder = [k for k in files() if "DSC_0106.JPG" in files()[k]][0]
        check("DSC_0106.NEF" in files()[old_folder] and xmp_rating("DSC_0106.xmp") == 3,
              "new session: the rated RAW was copied into the OLD session folder, next to its JPEG")

        print("\n== quit copies rated RAWs still on the card")
        page.keyboard.press("Space"); time.sleep(1.5)
        page.wait_for_function("[...galleryItems.values()].filter(i => i.hasJpeg).length >= 1", timeout=20000)
        last = ids(page)[-1][0]
        rate(page, last, 1)
        try:
            page.wait_for_function("document.getElementById('rated-copy-btn').textContent === 'COPY RATED RAWS (1)'", timeout=3000)
        except Exception:
            pass
        check(button_text(page) == "COPY RATED RAWS (1)", f"one rated RAW waiting ({button_text(page)!r})")
        page.evaluate("send({type: 'quit_app'})")
        try:
            page.wait_for_function("document.getElementById('quit-overlay') && !document.getElementById('quit-overlay').classList.contains('hidden')", timeout=5000)
        except Exception:
            pass
        svc.wait(60)
        check(f"{last}.NEF" in all_files() and xmp_rating(f"{last}.xmp") == 1, f"quitting copied it ({last}.NEF)")
        check(not errs, f"no JS errors {errs}")
        b.close()
finally:
    if svc.poll() is None:
        svc.terminate()
        try:
            svc.wait(15)
        except Exception:
            svc.kill()
log = open("/tmp/rated.log").read()
check("Traceback" not in log, "no errors in the service log")
unrated = [n for n in all_files() if n.endswith(".NEF") and n not in ("DSC_0101.NEF", "DSC_0103.NEF", "DSC_0105.NEF", "DSC_0106.NEF")]
print("   NEFs on the computer:", [n for n in all_files() if n.endswith(".NEF")])
print("\nFAILURES:" if failures else "\nALL CHECKS PASSED", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
