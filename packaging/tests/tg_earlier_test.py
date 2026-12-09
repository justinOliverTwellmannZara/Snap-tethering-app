"""Settings > Wireless 'Shots already on the device': all / none (TetherGallery stand-in).
Usage: python3 tg_earlier_test.py"""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request
from pathlib import Path
import websockets
sys.argv = [sys.argv[0]]
HERE = Path(__file__).resolve().parent
CAM, DEST, HOME, DEV = Path("/tmp/tecam"), Path("/tmp/tedest"), Path("/tmp/tehome"), Path("/tmp/tedev")
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg, flush=True)
    if not cond:
        failures.append(msg)


async def run(rule):
    for d in (CAM, DEST, HOME, DEV):
        shutil.rmtree(d, ignore_errors=True)
    CAM.mkdir(parents=True); (HOME / "Desktop").mkdir(parents=True); (DEV / "images").mkdir(parents=True)
    from PIL import Image
    for n in (1, 2):
        Image.new("RGB", (600, 400), (n * 40, 90, 160)).save(DEV / "images" / f"DSC_{n:04d}.JPG", "JPEG")
    dev = subprocess.Popen([sys.executable, str(HERE / "fake_tethergallery" / "server.py"), str(DEV), "8000"])
    env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST), HOME=str(HOME), FAKE_HAS_SETTINGS="1")
    snap = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                            stdout=open(f"/tmp/te_{rule}.log", "w"), stderr=subprocess.STDOUT)
    try:
        await asyncio.sleep(4)
        port = json.loads(urllib.request.urlopen("http://127.0.0.1:8766/service.json").read())["wsPort"]
        async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
            ev = []

            async def rd():
                async for m in ws:
                    ev.append(json.loads(m))
            t = asyncio.ensure_future(rd())
            await ws.send(json.dumps({"type": "wl_set_prefs", "prefs": {"earlier": rule}}))
            await ws.send(json.dumps({"type": "wl_mode", "on": True}))
            await ws.send(json.dumps({"type": "wl_connect", "host": "127.0.0.1:8000"}))
            await asyncio.sleep(6)
            got = sorted(e["capture"]["baseName"] for e in ev if e.get("type") == "file_received" and not e.get("isRaw"))
            st = [e for e in ev if e.get("type") == "wl_state"][-1]
            if rule == "all":
                check(got == ["DSC_0001", "DSC_0002"] and st["earlier"] == 0, f"'all': both brought in ({got})")
            else:
                check(got == [] and st["earlier"] == 0, f"'none': left on the device, nothing offered ({got}, {st['earlier']})")
            check(st["prefs"]["earlier"] == rule, "rule kept")
            await ws.send(json.dumps({"type": "quit_app"}))
            await asyncio.sleep(3)
            t.cancel()
    finally:
        for p in (dev, snap):
            try:
                p.terminate(); p.wait(10)
            except Exception:
                p.kill()


asyncio.run(run("all"))
asyncio.run(run("none"))
print("\nALL PASSED" if not failures else f"\n{len(failures)} FAILED:\n  " + "\n  ".join(failures))
sys.exit(1 if failures else 0)
