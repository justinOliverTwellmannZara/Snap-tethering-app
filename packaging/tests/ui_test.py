"""End-to-end UI test: real service + fake camera + headless Chromium.
Usage: python3 ui_test.py <screenshot dir> [dpr]"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
DPR = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
HERE = Path(__file__).resolve().parent
CAM = Path("/tmp/fakecam"); DEST = Path("/tmp/fakedest")
subprocess.run(["rm", "-rf", str(CAM), str(DEST)])
env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST),
           CAMERATETHER_EXIFTOOL=os.environ.get("TEST_EXIFTOOL", "exiftool"),
           PYTHONPATH=os.environ.get("TEST_PYTHONPATH", ""),
           FAKE_BUSY_MS="150", FAKE_WRITE_MS="700", FAKE_XFER_MS="250",
           FAKE_EXISTING="800", FAKE_INFO_MS="5")
log = open("/tmp/svc_ui.log", "w")
svc = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env, stdout=log, stderr=log)
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


try:
    time.sleep(3)
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=DPR)
        page.on("pageerror", lambda e: failures.append(f"JS error: {e}"))
        page.goto("http://127.0.0.1:8766/")
        page.wait_for_function("cameraConnected === true", timeout=25000)
        svclog = open("/tmp/svc_ui.log").read()
        check("card index: read 800 existing file(s)" in svclog, "card already holding 800 photos is read at connect")
        t_first = time.time()
        page.keyboard.press("Space")
        page.wait_for_function("galleryItems.size >= 1 && [...galleryItems.values()].some(i => i.hasJpeg)", timeout=20000)
        first = time.time() - t_first
        print(f"   first shot after connect arrived in {first:.2f}s")
        check(first < 3.5, f"first shot isn't held up by reading the card ({first:.2f}s)")
        time.sleep(0.5)
        for i in range(1, 5):
            page.keyboard.press("Space")
            page.wait_for_function(f"galleryItems.size >= {i+1}", timeout=20000)
            time.sleep(0.3)
        page.wait_for_function("Array.from(galleryItems.values()).filter(i=>i.hasJpeg && i.thumbBase64).length >= 5", timeout=30000)
        ids = page.evaluate("getFilteredSortedItems().map(i=>i.captureId)")
        check(len(ids) == 5, f"5 shots in the strip (got {len(ids)})")
        # let the last live preview land first (auto-show would replace the view)
        page.wait_for_function(f"view.captureId === '{ids[4]}'", timeout=20000)
        time.sleep(0.5)

        # --- fit view of shot 0, then 100% zoom at a spot, then browse ---
        page.evaluate(f"showShot('{ids[0]}')")
        page.wait_for_function(f"view.captureId === '{ids[0]}' && view.low.url", timeout=10000)
        page.mouse.dblclick(900, 380)
        page.wait_for_function("view.level === 1 && !!view.hi.url", timeout=15000)
        c0 = page.evaluate("normalizedPoint(stage.clientWidth/2, stage.clientHeight/2)")
        page.screenshot(path=str(OUT / "01_zoom100_shot1.png"))
        for k in range(1, 4):
            page.keyboard.press("ArrowRight")
            page.wait_for_function(f"view.captureId === '{ids[k]}' && !view.browse", timeout=15000)
            st = page.evaluate("({level: view.level, hiId: view.hi.captureId, c: normalizedPoint(stage.clientWidth/2, stage.clientHeight/2), badge: zoomBadge.textContent, w: view.hi.w, h: view.hi.h})")
            same = abs(st["c"]["u"] - c0["u"]) < 0.02 and abs(st["c"]["v"] - c0["v"]) < 0.02
            check(st["level"] == 1 and st["hiId"] == ids[k], f"shot {k+1}: still at 100% ({st['badge']}, {st['w']}x{st['h']})")
            check(same, f"shot {k+1}: same spot of the frame (center {st['c']} vs {c0})")
            page.screenshot(path=str(OUT / f"02_zoom100_shot{k+1}.png"))
        # 200% then browse back
        page.mouse.dblclick(720, 450)
        page.wait_for_function("view.level === 2", timeout=5000)
        page.keyboard.press("ArrowLeft")
        page.wait_for_function(f"view.captureId === '{ids[2]}' && !view.browse", timeout=15000)
        check(page.evaluate("view.level") == 2, "browsing at 200% keeps 200%")
        # thumbnail click while zoomed also keeps zoom
        page.evaluate(f"showShot('{ids[4]}')")
        page.wait_for_function(f"view.captureId === '{ids[4]}' && !view.browse", timeout=15000)
        check(page.evaluate("view.level") == 2, "filmstrip click keeps the zoom too")
        page.keyboard.press("Escape")
        page.wait_for_function(f"view.level === 0 && view.low.captureId === '{ids[4]}'", timeout=10000)
        check(True, "Esc returns to fit view of the shot being viewed")
        page.screenshot(path=str(OUT / "03_fit_after_browse.png"))

        # --- focus checker ---
        page.keyboard.press("KeyC")
        page.wait_for_function("focusCheck.full && focusCheck.data", timeout=20000)
        time.sleep(0.4)
        geo = page.evaluate("""(() => {
            const r = loupe.getBoundingClientRect();
            const s = fitScale(view.low); const iw = view.low.w*s, ih = view.low.h*s;
            return {loupe: [r.left, r.top, r.right, r.bottom], img: [view.tx, view.ty, view.tx+iw, view.ty+ih],
                    data: focusCheck.data, bgpos: loupeView.style.backgroundPosition, bgsize: loupeView.style.backgroundSize,
                    boxes: afOverlay.children.length, msg: loupeMsg.textContent};
        })()""")
        overlap = not (geo["loupe"][0] >= geo["img"][2] or geo["loupe"][2] <= geo["img"][0]
                       or geo["loupe"][1] >= geo["img"][3] or geo["loupe"][3] <= geo["img"][1])
        check(not overlap, f"docked loupe does not cover the photo (loupe {geo['loupe']}, photo {geo['img']})")
        check(geo["loupe"][2] > 1440 - 30 and geo["loupe"][1] < 30, "loupe spawns in the top-right corner")
        print("   focus:", geo["data"], geo["bgpos"], geo["bgsize"], "boxes:", geo["boxes"], "msg:", geo["msg"])
        page.screenshot(path=str(OUT / "04_focus_check_docked.png"))
        # an AF shot (A1) and a C6 shot
        for k in (1, 2, 3):
            page.evaluate(f"showShot('{ids[k]}')")
            page.wait_for_function(f"view.captureId === '{ids[k]}' && focusCheck.dataFor === '{ids[k]}' && focusCheck.full", timeout=20000)
            time.sleep(0.3)
            d = page.evaluate("({d: focusCheck.data, boxes: afOverlay.children.length, label: loupeLabel.textContent, msg: loupeMsg.textContent})")
            print("   shot", k + 1, d)
            check(d["d"]["found"] and d["boxes"] >= 1, f"shot {k+1}: AF point found and drawn on the photo")
            page.screenshot(path=str(OUT / f"05_focus_shot{k+1}.png"))
        # drag loupe away -> undocked; photo re-fits to full width
        hb = page.locator("#loupe-header").bounding_box()
        page.mouse.move(hb["x"] + 60, hb["y"] + 10)
        page.mouse.down(); page.mouse.move(300, 500, steps=8); page.mouse.up()
        time.sleep(0.4)
        und = page.evaluate("({docked: focusCheck.docked, left: loupe.getBoundingClientRect().left, inset: rightInset()})")
        check(not und["docked"] and und["inset"] == 0 and und["left"] < 400, f"loupe can be dragged away ({und})")
        page.screenshot(path=str(OUT / "06_loupe_moved.png"))
        page.locator("#loupe-title").dblclick()
        time.sleep(0.4)
        check(page.evaluate("focusCheck.docked && rightInset() > 0"), "double-click title bar snaps it back")

        # --- retired controls are gone; Capture One style at connect ---
        check(page.evaluate("!document.getElementById('control-policy') && !document.getElementById('release-btn') && !document.getElementById('quiet-listen-toggle')"),
              "camera link selector, UNLOCK CAMERA and quiet listening are removed")
        cfg = (CAM / "config_log.txt").read_text()
        svclog = open("/tmp/svc_ui.log").read()
        check("SET applicationmode=Application Mode 1" in cfg and "SET controlmode" not in cfg and "TRIGGER" not in cfg,
              "Application Mode 1 set, no control-mode command, no libgphoto2 trigger")

        # --- settings menus keep the picked value ---
        page.locator("#left-panel").evaluate("el => el.classList.add('open')")
        page.evaluate("requestSettings()")
        page.wait_for_selector(".setting-row[data-setting-name='iso'] select", timeout=10000)
        names = page.evaluate("[...document.querySelectorAll('.setting-row')].map(r => r.dataset.settingName)")
        check("drivemode" not in names and "capturemode" not in names and "exposurecompensation" not in names,
              f"Still Capture Mode / Exposure Compensation not listed ({names})")
        page.select_option(".setting-row[data-setting-name='iso'] select", "200")
        page.wait_for_function("(document.getElementById('settings-list').querySelector(\".setting-row[data-setting-name='iso'] select\")||{}).value === '200'", timeout=5000)
        time.sleep(1.0)
        v = page.evaluate("document.querySelector(\".setting-row[data-setting-name='iso'] select\").value")
        check(v == "200" and "SET iso=200" in (CAM / "config_log.txt").read_text(),
              f"ISO menu still shows the picked value after the camera confirms ({v!r})")
        page.locator("#left-panel").evaluate("el => el.classList.remove('open')")

        # --- RAW view ---
        time.sleep(3)  # RAWs copied (fake hold is short)
        page.evaluate(f"showShot('{ids[4]}')")
        page.wait_for_function(f"view.low.captureId === '{ids[4]}'", timeout=10000)
        page.keyboard.press("KeyR")
        page.wait_for_function("rawView && view.low.url && view.low.url.includes('raw=1')", timeout=20000)
        badge = page.evaluate("srcBadge.textContent")
        check(badge == "RAW", f"RAW view shows the RAW rendering (badge {badge!r})")
        page.screenshot(path=str(OUT / "06b_raw_view.png"))
        page.mouse.dblclick(720, 450)
        page.wait_for_function("view.level === 1 && view.hi.url && view.hi.url.includes('raw=1')", timeout=20000)
        check(True, "RAW view zooms into the full-size RAW rendering")
        page.keyboard.press("Escape")
        page.keyboard.press("KeyR")
        page.wait_for_function("!rawView && view.low.url && !view.low.url.includes('raw=1')", timeout=10000)
        check(page.evaluate("srcBadge.classList.contains('hidden')"), "RAW view off goes back to the JPEG")

        # --- app shooting speed: 6 clicks, 0.3 s apart ---
        n0 = page.evaluate("galleryItems.size")
        t_start = time.time()
        for _ in range(6):
            page.keyboard.press("Space")
            time.sleep(0.3)
        page.wait_for_function(f"galleryItems.size >= {n0 + 6}", timeout=40000)
        lines = [l.split() for l in (CAM / "config_log.txt").read_text().splitlines()]
        fires = [float(l[0]) for l in lines if len(l) > 2 and l[1] == "SET" and l[2].startswith("opcode=0x9207") and float(l[0]) >= t_start]
        span = fires[-1] - fires[0] if len(fires) >= 2 else 99
        print(f"   6 clicks fired over {span:.2f}s (clicks took {0.3*5:.1f}s)")
        check(len(fires) == 6 and span < 2.3, f"6 app shots fire back to back ({len(fires)} fired over {span:.2f}s)")
        page.wait_for_function(f"Array.from(galleryItems.values()).filter(i=>i.hasJpeg).length >= {n0 + 6}", timeout=40000)
        check(True, "all 6 JPEGs arrive after the burst")

        # --- COPY RAW off: JPEGs only; rating goes into the JPEG ---
        page.wait_for_function("rawPendingEl.textContent === ''", timeout=60000)  # earlier RAWs copied
        page.locator("#bottom-panel").evaluate("el => el.classList.add('open')")
        time.sleep(0.4)
        page.locator("#dest-group button[data-dest=card]").click()
        page.wait_for_function("destination === 'card'", timeout=5000)
        time.sleep(0.5)
        n1 = page.evaluate("galleryItems.size")
        for _ in range(2):
            page.keyboard.press("Space"); time.sleep(0.4)
        page.wait_for_function(f"[...galleryItems.values()].filter(i => i.hasJpeg).length >= {n1 + 2}", timeout=30000)
        time.sleep(4)
        last2 = page.evaluate("getFilteredSortedItems().slice(-2).map(i => [i.baseName, i.hasRaw, i.rawPending])")
        sess = DEST / page.evaluate("sessionFolder")
        nefs = [b for b, _, _ in last2 if (sess / (b + ".NEF")).exists()]
        check(not nefs and not any(r or p for _, r, p in last2), f"COPY RAW off: RAWs stay on the card ({last2})")
        page.keyboard.press("Digit3")
        time.sleep(1.5)
        bn = last2[-1][0]
        check((sess / (bn + ".xmp")).exists(), f"COPY RAW off: rating is saved with the JPEG ({bn}.xmp)")
        page.locator("#dest-group button[data-dest=both]").click()
        page.wait_for_function("destination === 'both'", timeout=5000)

        # --- edge panels open from 38 px away ---
        for el in ("#bottom-panel", "#left-panel", "#top-panel"):
            page.locator(el).evaluate("el => el.classList.remove('open')")
        page.mouse.move(720, 450); time.sleep(0.8)
        page.mouse.move(720, 30); time.sleep(0.5)
        check(page.evaluate("document.getElementById('top-panel').classList.contains('open')"),
              "top bar slides out with the pointer 30 px from the edge")
        page.mouse.move(720, 450); time.sleep(0.9)
        check(not page.evaluate("document.getElementById('top-panel').classList.contains('open')"),
              "and slides away again")
        page.mouse.move(720, 900 - 30); time.sleep(0.5)
        check(page.evaluate("document.getElementById('bottom-panel').classList.contains('open')"),
              "bottom panel slides out 30 px from the edge")

        # --- filmstrip as a right-hand panel ---
        page.locator("#strip-side-btn").click()
        time.sleep(0.5)
        st = page.evaluate("""({inRight: rightPanel.contains(filmstripEl), open: rightPanel.classList.contains('open'),
                               thumbs: filmstripTrack.children.length, inset: rightInset(),
                               loupeRight: parseFloat(loupe.style.right), btn: stripSideBtn.textContent,
                               ctrlInBottom: document.getElementById('bottom-panel').contains(document.getElementById('shoot-btn'))})""")
        check(st["inRight"] and st["open"] and st["thumbs"] > 5 and st["ctrlInBottom"],
              f"filmstrip moves to its own right panel, buttons stay at the bottom ({st})")
        check(st["inset"] > 290 and st["loupeRight"] > 290, "photo and docked focus checker make room for it")
        page.screenshot(path=str(OUT / "06c_strip_right.png"))
        page.locator("#right-panel .pin-btn").click()
        page.mouse.move(400, 450); time.sleep(1.0)
        check(page.evaluate("rightPanel.classList.contains('open')"), "right filmstrip panel can be pinned")
        page.locator("#right-panel .pin-btn").click()
        page.mouse.move(400, 450); time.sleep(1.0)
        check(not page.evaluate("rightPanel.classList.contains('open')"), "unpinned, it slides away")
        page.mouse.move(1440 - 30, 450); time.sleep(0.5)
        check(page.evaluate("rightPanel.classList.contains('open')"), "and slides out again near the right edge")
        page.evaluate(f"showShot('{ids[1]}')")
        time.sleep(0.5)
        page.locator("#strip-side-btn").click()
        time.sleep(0.5)
        check(page.evaluate("!rightPanel.contains(filmstripEl) && !document.body.classList.contains('strip-right')"),
              "MOVE TO BOTTOM puts it back")

        # --- new session ---
        old_folder = page.evaluate("sessionFolder")
        page.locator("#bottom-panel").evaluate("el => el.classList.add('open')")
        page.locator("#new-session-btn").click()
        page.wait_for_selector("#confirm:not(.hidden)", timeout=5000)
        page.locator("#confirm-ok").click()
        page.wait_for_function("galleryItems.size === 0 && filmstripTrack.children.length === 0", timeout=10000)
        page.wait_for_function(f"sessionFolder && sessionFolder !== {json.dumps(old_folder)}", timeout=10000)
        check(page.evaluate("!emptyState.classList.contains('hidden')"), "new session clears the strip and the photo")
        page.screenshot(path=str(OUT / "07_new_session.png"))
        page.keyboard.press("Space")
        page.wait_for_function("galleryItems.size === 1", timeout=20000)
        new_folder = page.evaluate("sessionFolder")
        # JPEG + RAW per shot, 2 JPEG-only shots + 1 .xmp -- plus (4.9.4) the RATED card-only
        # shot's RAW, which "Start new session" copies into this old folder
        n_old_expected = 2 * n0 + 12 + 2 + 1 + 1
        for _ in range(60):
            files_new = sorted(p.name for p in (DEST / new_folder).glob("*"))
            files_old = sorted(p.name for p in (DEST / old_folder).glob("*"))
            if len(files_new) == 2 and len(files_old) == n_old_expected:
                break
            time.sleep(0.5)
        check(len(files_new) == 2 and len(files_old) == n_old_expected, f"old session files stay put ({len(files_old)}), new shot goes to new folder ({files_new})")
        page.screenshot(path=str(OUT / "08_first_shot_new_session.png"))

        # --- QUIT button ---
        page.keyboard.press("Space")
        page.wait_for_function("galleryItems.size === 2", timeout=20000)
        page.locator("#top-panel").evaluate("el => el.classList.add('open')")
        page.locator("#quit-btn").click()
        page.wait_for_selector("#confirm:not(.hidden)", timeout=5000)
        page.screenshot(path=str(OUT / "09_quit_confirm.png"))
        page.locator("#confirm-ok").click()
        page.wait_for_selector("#quit-overlay:not(.hidden)", timeout=5000)
        page.screenshot(path=str(OUT / "10_quitting.png"))
        try:
            code = svc.wait(40)
        except subprocess.TimeoutExpired:
            code = None
        log.flush()
        svclog = open("/tmp/svc_ui.log").read()
        check(code == 0, f"QUIT button stops the service cleanly (exit code {code})")
        files_new = sorted(p.name for p in (DEST / new_folder).glob("*"))
        check(len(files_new) == 4, f"RAW still on the card is copied before quitting ({files_new})")
        check("Traceback" not in svclog and "Fatal Python error" not in svclog, "no errors in the log")
        check("camera connection closed" in svclog, "camera connection closed properly")
        b.close()
finally:
    svc.terminate()
    try:
        svc.wait(10)
    except Exception:
        svc.kill()

print("\nFAILURES:" if failures else "\nALL CHECKS PASSED", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
