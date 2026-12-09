"""Snap Wireless Mode with a TetherGallery device (stand-in: fake_tethergallery/
server.py, which serves the device's real page). Usage: python3 tg_engine_test.py"""
import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websockets
from PIL import Image

HERE = Path(__file__).resolve().parent
CAM, DEST, HOME, DEV = Path("/tmp/tgcam"), Path("/tmp/tgdest"), Path("/tmp/tghome"), Path("/tmp/tgdev")
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg, flush=True)
    if not cond:
        failures.append(msg)


def shoot(n):
    b = io.BytesIO()
    Image.new("RGB", (1200, 800), (n * 30 % 255, 90, 160)).save(b, "JPEG", quality=90)
    p = DEV / "images" / f"DSC_{n:04d}.JPG"
    p.write_bytes(b.getvalue())
    os.utime(p, (time.time(), time.time() + n * 0.001))
    return p.name


def dev_get(path):
    return urllib.request.urlopen("http://127.0.0.1:8000" + path, timeout=5).read().decode()


class Client:
    def __init__(self, ws):
        self.ws, self.events = ws, []
        self.task = asyncio.ensure_future(self._read())

    async def _read(self):
        try:
            async for m in self.ws:
                self.events.append(json.loads(m))
        except Exception:
            pass

    async def send(self, o):
        await self.ws.send(json.dumps(o))

    def mark(self):
        return len(self.events)

    async def wait(self, pred, timeout=20.0, since=0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            for e in self.events[since:]:
                if pred(e):
                    return e
            await asyncio.sleep(0.05)
        return None

    def last(self, t):
        x = [e for e in self.events if e.get("type") == t]
        return x[-1] if x else {}


def received(c, since=0):
    return [e for e in c.events[since:] if e.get("type") == "file_received" and not e.get("isRaw")]


async def main():
    for d in (CAM, DEST, HOME, DEV):
        shutil.rmtree(d, ignore_errors=True)
    CAM.mkdir(parents=True); (HOME / "Desktop").mkdir(parents=True); (DEV / "images").mkdir(parents=True)
    shoot(1); shoot(2)
    dev = subprocess.Popen([sys.executable, str(HERE / "fake_tethergallery" / "server.py"), str(DEV), "8000"],
                           env=dict(os.environ, FAKE_TG_BATTERY="3.87V"))
    env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST), HOME=str(HOME), FAKE_HAS_SETTINGS="1")
    snap = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                            stdout=open("/tmp/tg_engine.log", "w"), stderr=subprocess.STDOUT)
    try:
        await asyncio.sleep(4)
        port = json.loads(urllib.request.urlopen("http://127.0.0.1:8766/service.json").read())["wsPort"]
        async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
            c = Client(ws)
            await c.wait(lambda e: e.get("type") == "camera_status")
            await c.send({"type": "wl_mode", "on": True})
            await c.send({"type": "wl_connect", "host": "http://127.0.0.1:8000"})
            st = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("state") == "connected", 20)
            check(st is not None and st.get("kind") == "TetherGallery", f"TetherGallery recognised ({st and st.get('kind')})")
            check(st is not None and st["earlier"] == 2, f"2 earlier shots offered ({st and st['earlier']})")
            cam = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("camera"), 10)
            check(cam is not None and cam["camera"] == "Nikon D810", "camera name from the device")

            m = c.mark()
            t0 = time.time()
            shoot(3)
            fr = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 15, m)
            check(fr is not None and fr["capture"]["baseName"] == "DSC_0003", "new shot arrives")
            if fr:
                print(f"       ({time.time() - t0:.2f} s after it appeared on the device)")
                saved = Path(fr["path"])
                check(saved.read_bytes() == (DEV / "images/DSC_0003.JPG").read_bytes(), "saved whole in Snap's session")
            cid3 = fr["capture"]["captureId"] if fr else ""
            m = c.mark()
            shoot(4); shoot(5)
            await asyncio.sleep(3)
            names = [e["capture"]["baseName"] for e in received(c, m)]
            check(names == ["DSC_0004", "DSC_0005"], f"two quick shots, in order ({names})")
            cid4 = next((e["capture"]["captureId"] for e in received(c) if e["capture"]["baseName"] == "DSC_0004"), "")

            # 5.6: stars stay in Snap -- the device's Like / Reject are never touched, and the iPad's don't change Snap
            def dev_marks():
                f = DEV / "state.json"
                return json.loads(f.read_text()).get("marks", {}) if f.exists() else {}
            before = dict(dev_marks())
            m = c.mark()
            await c.send({"type": "set_rating", "captureId": cid3, "rating": 2})
            rc = await c.wait(lambda e: e.get("type") == "rating_changed" and e.get("captureId") == cid3, 10, m)
            await asyncio.sleep(1.5)
            check(rc is not None and rc["rating"] == 2, "2 stars in Snap")
            check(dev_marks() == before, "...and nothing sent to the device")
            m = c.mark()
            dev_get("/cgi-bin/do_commands.py?command=like_add&file=DSC_0004.JPG")
            await asyncio.sleep(2)
            check(not [e for e in c.events[m:] if e.get("type") == "rating_changed"], "a Like on the iPad doesn't change Snap's stars")
            # battery (this stand-in reports 3.87 V on one cell)
            b = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("battery"), 15)
            check(b is not None and b["battery"].get("percent") == 62 and b["battery"].get("estimated"),
                  f"device battery from its voltage ({b and b.get('battery')})")
            lh = c.last("wl_state")
            check(lh.get("lastHeard") and abs(lh["now"] - lh["lastHeard"]) < 3, "last heard from the device: just now")

            # earlier shots
            m = c.mark()
            await c.send({"type": "wl_import_earlier"})
            await asyncio.sleep(3)
            names = sorted(e["capture"]["baseName"] for e in received(c, m))
            check(names == ["DSC_0001", "DSC_0002"], f"earlier shots on request ({names})")

            # device restarts -> reconnect, missed shot comes in
            dev.terminate(); dev.wait(5)
            st = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("state") == "waiting", 20)
            check(st is not None, "device gone: trying again")
            shoot(6)
            dev = subprocess.Popen([sys.executable, str(HERE / "fake_tethergallery" / "server.py"), str(DEV), "8000"])
            m = c.mark()
            fr6 = await c.wait(lambda e: e.get("type") == "file_received" and e["capture"]["baseName"] == "DSC_0006", 40, m)
            check(fr6 is not None, "back: the shot taken meanwhile comes in")
            await asyncio.sleep(2)
            allnames = sorted(e["capture"]["baseName"] for e in received(c))
            check(allnames == [f"DSC_000{i}" for i in range(1, 7)], f"no duplicates ({allnames})")

            # CLEAR THE DEVICE (its Cmd+U + reload)
            m = c.mark()
            await c.send({"type": "wl_erase_device"})
            done = await c.wait(lambda e: e.get("type") == "wl_state" and not e.get("erasing") and e.get("onDevice") == 0
                                and e.get("state") == "connected", 20, m)
            check(done is not None and not list((DEV / "images").iterdir()), "clear: device emptied, still connected")
            m = c.mark()
            shoot(1)
            fr = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 15, m)
            check(fr is not None and fr["capture"]["baseName"] == "DSC_0001_2",
                  f"after clearing, numbering starts over and shots still come in ({fr and fr['capture']['baseName']})")

            # Settings: engine values, kept on disk, used for new files
            m = c.mark()
            await c.send({"type": "settings_get"})
            se = await c.wait(lambda e: e.get("type") == "settings", 10, m)
            check(se is not None and se["settings"]["sessionPattern"] == "Snap Session {date} {time}"
                  and se["sessionExample"].startswith("Snap Session "), "settings_get: defaults and an example name")
            m = c.mark()
            await c.send({"type": "settings_set", "settings": {"filePrefix": "JOB", "sessionPattern": "{job} {date}",
                                                               "jobName": "Gala", "ratingsWrite": "sidecar", "lcdHoldSec": "x"}})
            se = await c.wait(lambda e: e.get("type") == "settings", 10, m)
            check(se is not None and se["settings"]["filePrefix"] == "JOB" and se["sessionExample"].startswith("Gala 20")
                  and se["settings"]["lcdHoldSec"] == se["defaults"]["lcdHoldSec"], f"settings_set: kept, bad number ignored ({se})")
            saved = json.loads((HOME / "Library/Application Support/Snap/settings.json").read_text())
            check(saved.get("filePrefix") == "JOB" and saved.get("jobName") == "Gala", "settings saved to disk")
            m = c.mark()
            shoot(8)
            fr = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 15, m)
            check(fr is not None and Path(fr["path"]).name == "JOB_DSC_0008.JPG", f"file prefix used ({fr and Path(fr['path']).name})")
            await c.send({"type": "settings_reset"})
            await asyncio.sleep(1)
            check(c.last("settings")["settings"]["filePrefix"] == "", "settings_reset")

            await c.send({"type": "wl_mode", "on": False})
            await asyncio.sleep(1)
            m = c.mark()
            shoot(7)
            await asyncio.sleep(2)
            check(not received(c, m), "mode off: nothing more")
            await c.send({"type": "quit_app"})
            await c.wait(lambda e: e.get("type") == "quit_done", 30)
    finally:
        for p in (dev, snap):
            try:
                p.terminate(); p.wait(10)
            except Exception:
                p.kill()
    leaks = [ln for ln in Path("/tmp/tg_engine.log").read_text().splitlines() if "[wireless]" in ln and "DSC_" in ln]
    check(not leaks, f"no file names in the log ({leaks[:2]})")


asyncio.run(main())
print("\nALL PASSED" if not failures else f"\n{len(failures)} FAILED:\n  " + "\n  ".join(failures))
sys.exit(1 if failures else 0)
