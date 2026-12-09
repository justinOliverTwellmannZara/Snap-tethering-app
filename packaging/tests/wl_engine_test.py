"""Snap 5.4 Wireless Mode, engine side, against the REAL InstaTether app.py
(unchanged; a stand-in for its gphoto2 wrapper, shots = JPEGs written into
its static/images folder the way gphoto2 does).

Needs: a Python with flask / flask-socketio / watchdog / piexif / pillow /
pyftpdlib for the device (DEVICE_PY), the InstaTether source (DEVICE_SRC),
and tests/fake_instatether_gp (stand-in wrapper).
Usage: DEVICE_PY=... DEVICE_SRC=.../instatether3 python3 wl_engine_test.py"""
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
sys.path.insert(0, str(HERE.parent.parent / "native_service"))
from wireless import SocketIO  # noqa: E402  (also used as the "iPad")

CAM, DEST, HOME = Path("/tmp/wlcam"), Path("/tmp/wldest"), Path("/tmp/wlhome")
DEV = Path("/tmp/wldev")
DEVICE_PY = os.environ.get("DEVICE_PY", sys.executable)
DEVICE_SRC = Path(os.environ.get("DEVICE_SRC", "instatether3"))
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg, flush=True)
    if not cond:
        failures.append(msg)


def jpeg(n, w=1200, h=800):
    im = Image.new("RGB", (w, h), ((n * 40) % 255, 120, 200))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    return b.getvalue()


def shoot(n, slow=False):
    """What gphoto2 --capture-tethered does: the file appears, then fills."""
    data = jpeg(n)
    p = DEV / "static" / "images" / f"DSC_{n:04d}.JPG"
    with open(p, "wb") as f:
        if slow:  # announced before it's complete
            f.write(data[:len(data) // 3]); f.flush(); time.sleep(0.8)
            f.write(data[len(data) // 3:])
        else:
            f.write(data)
    return p.name


def start_device(wipe=True):
    if wipe:
        shutil.rmtree(DEV, ignore_errors=True)
        shutil.copytree(DEVICE_SRC, DEV)
        shutil.rmtree(DEV / "static" / "images", ignore_errors=True)
        shutil.rmtree(DEV / "static" / "thumbnails", ignore_errors=True)
        (DEV / "static" / "images").mkdir(parents=True)
        (DEV / "static" / "stars.txt").write_text("")
        (DEV / "static" / "selects.txt").write_text("")
    env = dict(os.environ, PYTHONPATH=str(HERE / "fake_instatether_gp"))
    return subprocess.Popen([DEVICE_PY, "app.py"], cwd=str(DEV), env=env,
                            stdout=open("/tmp/wl_device.log", "a"), stderr=subprocess.STDOUT)


def start_snap():
    subprocess.run(["rm", "-rf", str(CAM), str(DEST), str(HOME)])
    CAM.mkdir(parents=True)
    (HOME / "Desktop").mkdir(parents=True)
    env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST), HOME=str(HOME), FAKE_HAS_SETTINGS="1")
    return subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                            stdout=open("/tmp/wl_engine.log", "w"), stderr=subprocess.STDOUT)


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


def device_file(name):
    return (DEV / "static" / name).read_text().split("\n")


async def main():
    dev = start_device()
    snap = start_snap()
    try:
        await asyncio.sleep(4)
        # two shots already on the device before Snap connects
        early = [shoot(1), shoot(2)]
        # ... and someone pressed its "Remove Stars": its page now fails (HTTP 500)
        # and, freshly started, its folder watch isn't running yet
        (DEV / "static" / "stars.txt").unlink()
        (DEV / "static" / "selects.txt").unlink()
        port = json.loads(urllib.request.urlopen("http://127.0.0.1:8766/service.json").read())["wsPort"]
        async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
            c = Client(ws)
            await c.wait(lambda e: e.get("type") == "camera_status")
            m = c.mark()
            await c.send({"type": "wl_status"})
            await asyncio.sleep(1)
            check(not [e for e in c.events[m:] if str(e.get("type", "")).startswith("wl_")],
                  "mode off: no wl_* events")
            await c.send({"type": "wl_mode", "on": True})
            await c.send({"type": "wl_connect", "host": "127.0.0.1"})
            st = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("state") == "connected", 20)
            check(st is not None, f"connected despite the device's broken page ({st and st.get('transport')})")
            check((DEV / "static/stars.txt").exists() and (DEV / "static/selects.txt").exists(),
                  "the device's star / select lists were repaired")
            check(st is not None and st["earlier"] == 2 and st["onDevice"] == 2,
                  f"the 2 earlier shots are offered, not pulled ({st and (st.get('earlier'), st.get('onDevice'), st.get('received'))})")

            # new shots: one written slowly (announced while incomplete)
            m = c.mark()
            n3 = shoot(3, slow=True)
            fr = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 20, m)
            check(fr is not None and fr["capture"]["baseName"] == "DSC_0003", "shot 3 arrives like a tethered shot")
            pv = await c.wait(lambda e: e.get("type") == "preview_ready", 10, m)
            check(pv is not None, "preview for the filmstrip / photo view")
            saved = Path(fr["path"]) if fr else Path("/x")
            check(saved.exists() and saved.read_bytes() == (DEV / "static/images" / n3).read_bytes(),
                  "saved whole, byte for byte, in Snap's session folder")
            check(saved.parent.name.startswith("Snap Session"), "in Snap's session folder")
            cid3 = fr["capture"]["captureId"] if fr else ""

            # 5.6: stars stay in Snap -- nothing goes to the device, and the iPad's marks don't change Snap
            m = c.mark()
            await c.send({"type": "set_rating", "captureId": cid3, "rating": 3})
            await asyncio.sleep(1.5)
            check(n3 not in device_file("stars.txt"), "Snap rating 3 -> the device is left alone")
            m = c.mark()
            n4 = shoot(4)
            fr4 = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 20, m)
            cid4 = fr4["capture"]["captureId"] if fr4 else ""
            await asyncio.sleep(0.5)
            ipad = SocketIO("127.0.0.1", 8000, lambda n, d: None, lambda r: None)
            ipad.connect()
            ipad.emit("check_toggle", n4)
            ipad.emit("star_get", n4)
            await asyncio.sleep(2)
            check(not [e for e in c.events[m:] if e.get("type") == "rating_changed" and e.get("captureId") == cid4],
                  "an iPad select doesn't change Snap's stars")
            ipad.close()
            st = c.last("wl_state")
            check(st.get("battery") is None, "InstaTether stand-in: no battery reported")

            # earlier shots on request
            m = c.mark()
            await c.send({"type": "wl_import_earlier"})
            got = set()
            t0 = time.time()
            while time.time() - t0 < 20 and len(got) < 2:
                for e in c.events[m:]:
                    if e.get("type") == "file_received":
                        got.add(e["capture"]["baseName"])
                await asyncio.sleep(0.2)
            check(got == {"DSC_0001", "DSC_0002"}, f"earlier shots brought in on request ({sorted(got)})")

            # the device drops out; a shot is taken meanwhile; it comes back
            dev.terminate(); dev.wait(10)
            st = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("state") == "waiting", 20)
            check(st is not None, "device gone: 'trying again'")
            n5 = shoot(5)
            dev = start_device(wipe=False)
            m = c.mark()
            fr5 = await c.wait(lambda e: e.get("type") == "file_received" and e["capture"]["baseName"] == "DSC_0005", 40, m)
            check(fr5 is not None, "back: the shot taken while it was away comes in")
            await asyncio.sleep(2)
            names = sorted(e["capture"]["baseName"] for e in c.events if e.get("type") == "file_received")
            check(names == ["DSC_0001", "DSC_0002", "DSC_0003", "DSC_0004", "DSC_0005"], f"no duplicates ({names})")
            # the iPad's "Erase all images and reset": names start over -> kept apart in Snap
            ipad = SocketIO("127.0.0.1", 8000, lambda n, d: None, lambda r: None)
            ipad.connect()
            ipad.emit("full_reset")
            await asyncio.sleep(4)
            ipad.close()
            m = c.mark()
            shoot(3)
            fr = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 20, m)
            check(fr is not None and fr["capture"]["baseName"] == "DSC_0003_2",
                  f"after a device reset, a repeated name is kept apart ({fr and fr['capture']['baseName']})")

            # CLEAR THE DEVICE (Remove Stars + Erase all images and reset, in one go)
            ipad = SocketIO("127.0.0.1", 8000, lambda n, d: None, lambda r: None)
            ipad.connect()
            ipad.emit("check_toggle", "DSC_0003.JPG")
            ipad.close()
            await asyncio.sleep(1)
            m = c.mark()
            await c.send({"type": "wl_erase_device"})
            busy = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("erasing"), 5, m)
            done = await c.wait(lambda e: e.get("type") == "wl_state" and not e.get("erasing") and e.get("state") == "connected", 30, (c.events.index(busy) + 1) if busy else m)
            check(busy is not None and done is not None, "clear: runs and finishes, still connected")
            imgs = list((DEV / "static/images").iterdir())
            check(not imgs, f"clear: the device's shots are gone ({len(imgs)} left)")
            st_txt, se_txt = (DEV / "static/stars.txt"), (DEV / "static/selects.txt")
            check(st_txt.exists() and se_txt.exists() and not st_txt.read_text().strip() and not se_txt.read_text().strip(),
                  "clear: stars and selects empty -- and the files are there")
            code = urllib.request.urlopen("http://127.0.0.1:8000/").status
            check(code == 200, "clear: the device's own page still loads (its Remove Stars alone breaks it)")
            check(any(p.name.startswith("DSC_0001") for p in Path(fr["path"]).parent.iterdir()), "clear: Snap keeps its copies")
            check(not (c.last("wl_marks").get("shots")), "clear: Snap's copies no longer linked to the device")
            m = c.mark()
            shoot(1)
            fr1 = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 20, m)
            check(fr1 is not None and fr1["capture"]["baseName"] == "DSC_0001_2",
                  f"after clearing, the next shot comes in (name kept apart: {fr1 and fr1['capture']['baseName']})")

            # mode off, then on again: straight back to the same device
            await c.send({"type": "wl_mode", "on": False})
            await asyncio.sleep(1)
            m = c.mark()
            await c.send({"type": "wl_mode", "on": True})
            st = await c.wait(lambda e: e.get("type") == "wl_state" and e.get("state") == "connected", 20, m)
            check(st is not None and st["earlier"] == 0, "mode on again: reconnects to the last device by itself, nothing re-offered")

            # mode off: disconnects, silent
            await c.send({"type": "wl_mode", "on": False})
            await asyncio.sleep(1)
            m = c.mark()
            shoot(6)
            await asyncio.sleep(3)
            check(not [e for e in c.events[m:] if e.get("type") in ("file_received",) or str(e.get("type")).startswith("wl_")],
                  "mode off: nothing more from the device")
            await c.send({"type": "quit_app"})
            q = await c.wait(lambda e: e.get("type") == "quit_done", 30)
            check(q is not None, "quit_done")
    finally:
        for p in (dev, snap):
            try:
                p.terminate(); p.wait(10)
            except Exception:
                p.kill()
    text = Path("/tmp/wl_engine.log").read_text()
    leaks = [ln for ln in text.splitlines() if "[wireless]" in ln and "DSC_" in ln]
    check(not leaks, f"Wireless log lines carry no file names ({leaks[:2]})")


asyncio.run(main())
print("\nALL PASSED" if not failures else f"\n{len(failures)} FAILED:\n  " + "\n  ".join(failures))
sys.exit(1 if failures else 0)
