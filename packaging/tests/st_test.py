import os, subprocess, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright
CAM = Path("/tmp/fakecam"); subprocess.run(["rm", "-rf", str(CAM), "/tmp/fakedest"])
env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST="/tmp/fakedest", FAKE_LOG_POLLS="1",
           CAMERATETHER_EXIFTOOL=os.environ.get("TEST_EXIFTOOL", "exiftool"), PYTHONPATH=os.environ.get("TEST_PYTHONPATH", ""))
svc = subprocess.Popen([sys.executable, "run_fake_service.py"], env=env, stdout=open("/tmp/st.log", "w"), stderr=subprocess.STDOUT)
marks = {}
def mark(k): marks[k] = time.time()
try:
    time.sleep(3)
    with sync_playwright() as p:
        b = p.chromium.launch(); page = b.new_page(viewport={"width": 1440, "height": 900})
        errs = []; page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto("http://127.0.0.1:8766/"); page.wait_for_function("cameraConnected === true", timeout=15000)
        mark("normal"); time.sleep(3)
        page.evaluate("stStart()"); page.click("#st-buttons button.primary")
        mark("slow"); time.sleep(4)
        page.keyboard.press("Space"); time.sleep(0.5)  # app shutter must be refused
        page.click("text=Doesn't work"); mark("silent"); time.sleep(4)
        (CAM / "shoot").touch()  # physical shot during silence
        time.sleep(3)
        page.click("text=Doesn't work"); mark("closed"); time.sleep(4)
        page.click("text=Doesn't work"); mark("after"); time.sleep(4)
        print("result dialog:", page.locator("#st-text").inner_text().splitlines()[-1])
        page.screenshot(path="/tmp/st_result.png")
        gal = page.evaluate("galleryItems.size")
        print("shot taken during silent step arrived in app:", gal >= 1, "| JS errors:", errs)
        # quiet listening via toggle
        page.evaluate("quietToggle.checked = true; quietToggle.dispatchEvent(new Event('change'))")
        mark("quiet"); time.sleep(4); mark("end")
        b.close()
finally:
    svc.terminate(); svc.wait(10)
lines = [l.split(" ", 1) for l in (CAM / "config_log.txt").read_text().splitlines()]
order = ["normal", "slow", "silent", "closed", "after", "quiet", "end"]
for a, z in zip(order, order[1:]):
    t0, t1 = marks[a] + 0.5, marks[z]
    seg = [e.strip() for t, e in lines if t0 <= float(t) < t1]
    polls = seg.count("POLL")
    other = sorted(set(e for e in seg if e != "POLL"))
    print(f"{a:7s} {polls / (t1 - t0):5.1f} polls/s  other: {other}")
print([l for l in open("/tmp/st.log") if "Shooting from the app is paused" in l or "SCREEN TEST" in l][:8])
