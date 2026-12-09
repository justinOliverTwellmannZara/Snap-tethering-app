"""Snap 5.3 TimeLapse Mode, engine side: the real Snap engine + fake camera,
driven over the WebSocket exactly as the window does.

  * TimeLapse Mode off: no tl_* events, Snap shots named CT_ / saved in Snap's session
  * mode on: test shot (ordinary Snap shot) measures the camera
  * a timelapse of 4 frames at 2 s -> TL_000001... in its own folder, then it finishes
  * while it runs: Snap's shutter / SAVE TO / new session refused (notice),
    camera setting changes queued between frames
  * pause: Snap's shutter works again (CT_ shot in Snap's folder); resume; stop
  * frame pictures over HTTP; review list/open; planner; export (H.264 + JPEG sequence)
  * logs: no folder names
Runs for each SAVE TO mode given (default: computer card both).
Usage: python3 tl_engine_test.py [computer|card|both ...]"""
import asyncio
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websockets

HERE = Path(__file__).resolve().parent
CAM, DEST, HOME = Path("/tmp/tlcam"), Path("/tmp/tldest"), Path("/tmp/tlhome")
TLDIR = Path("/tmp/tl dest/My Timelapses")
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg, flush=True)
    if not cond:
        failures.append(msg)


def start(log):
    subprocess.run(["rm", "-rf", str(CAM), str(DEST), str(HOME), "/tmp/tl dest"])
    CAM.mkdir(parents=True)
    (HOME / "Desktop").mkdir(parents=True)
    env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST), HOME=str(HOME),
               FAKE_W="1800", FAKE_H="1200", FAKE_WRITE_MS="100", FAKE_XFER_MS="40", FAKE_BUSY_MS="60",
               FAKE_HOLD="1", FAKE_RAW_IDLE="0.5", FAKE_HAS_SETTINGS="1")
    return subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                            stdout=open(log, "w"), stderr=subprocess.STDOUT)


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.events = []
        self.task = asyncio.ensure_future(self._read())

    async def _read(self):
        try:
            async for m in self.ws:
                self.events.append(json.loads(m))
        except Exception:
            pass

    async def send(self, obj):
        await self.ws.send(json.dumps(obj))

    async def wait(self, pred, timeout=20.0, since=0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            for e in self.events[since:]:
                if pred(e):
                    return e
            await asyncio.sleep(0.05)
        return None

    def mark(self):
        return len(self.events)

    def of(self, t, since=0):
        return [e for e in self.events[since:] if e.get("type") == t]

    def last_state(self):
        st = self.of("tl_state")
        return st[-1] if st else {}


def http(path):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8766" + path, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def snap_files():
    return sorted(str(p.relative_to(DEST)) for p in DEST.rglob("*") if p.is_file())


async def run(mode):
    print(f"== SAVE TO {mode}")
    log = f"/tmp/tl_engine_{mode}.log"
    svc = start(log)
    try:
        await asyncio.sleep(4)
        port = json.loads(http("/service.json")[1])["wsPort"]
        async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
            c = Client(ws)
            await c.wait(lambda e: e.get("type") == "camera_status" and e.get("status") == "READY")
            await c.send({"type": "set_destination", "mode": mode})
            await c.wait(lambda e: e.get("type") == "destination" and e.get("mode") == mode, 15)

            # --- TimeLapse Mode off: Snap exactly as before
            m = c.mark()
            await c.send({"type": "tl_status"})
            await c.send({"type": "capture"})
            got = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 20, m)
            check(got is not None, "mode off: a Snap shot arrives")
            await asyncio.sleep(1.5)
            check(not [e for e in c.events[m:] if str(e.get("type", "")).startswith("tl_")],
                  "mode off: no TimeLapse events at all")
            snap_shot = got["capture"]["baseName"] if got else ""
            check(mode != "computer" or snap_shot.startswith("CT_"), f"mode off: Snap's own name ({snap_shot})")

            # --- mode on
            m = c.mark()
            await c.send({"type": "tl_mode", "on": True})
            st = await c.wait(lambda e: e.get("type") == "tl_state", 10, m)
            check(st is not None and st["state"] == "idle", "mode on: tl_state idle")
            await c.send({"type": "tl_hello"})
            pr = await c.wait(lambda e: e.get("type") == "tl_prefs", 10, m)
            check(pr is not None and pr["prefs"]["destination"] == str(DEST),
                  "default timelapse folder = where Snap saves its sessions")
            TLDIR.mkdir(parents=True, exist_ok=True)
            sched = {"interval": 2.5, "start": {"mode": "now"}, "stop": {"mode": "frames", "frames": 4},
                     "windows": {"enabled": False, "ranges": [{"start": "06:00", "end": "20:00"}],
                                 "days": [0, 1, 2, 3, 4, 5, 6]}}
            await c.send({"type": "tl_set_prefs", "prefs": {"destination": str(TLDIR), "sessionLabel": "Bridge east",
                                                            "schedule": sched}})
            await c.wait(lambda e: e.get("type") == "tl_prefs" and "My Timelapses" in e["prefs"]["destination"], 10, m)

            # planner
            await c.send({"type": "tl_calculate", "reqId": 7, "videoSec": 10, "fps": 24, "shootSec": 3600})
            calc = await c.wait(lambda e: e.get("type") == "tl_calc" and e.get("reqId") == 7, 10, m)
            check(calc is not None and calc["ok"] and calc["frames"] == 240 and abs(calc["interval"] - 15.0) < 0.2,
                  f"planner: 10 s at 24 fps over 1 h -> {calc and calc.get('interval')} s, {calc and calc.get('frames')} frames")

            # test shot = an ordinary Snap shot, measures the camera
            m = c.mark()
            before = snap_files()
            await c.send({"type": "tl_test_shot"})
            tf = await c.wait(lambda e: e.get("type") == "tl_test_frame", 20, m)
            check(tf is not None, "test shot arrived")
            meas = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("cycleMeasured"), 15, m)
            check(meas is not None, f"test shot measured the camera (shortest interval {meas and meas['minInterval']} s)")
            await asyncio.sleep(1)
            new = [f for f in snap_files() if f not in before]
            check(new and all(f.startswith("Snap Session") for f in new), f"test shot saved in Snap's session ({new})")

            # --- start
            m = c.mark()
            await c.send({"type": "tl_start"})
            st = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "shooting", 10, m)
            refused = c.of("tl_start_refused", m)
            check(st is not None, f"timelapse started {refused[0]['errors'] if refused else ''}")
            sid = st["session"]["sid"] if st else ""
            folder = Path(st["session"]["folder"]) if st else Path("/nonexistent")
            check(folder.parent == TLDIR and folder.name.startswith("Snap TimeLapse ") and folder.name.endswith(" - Bridge east"),
                  "session folder: Snap TimeLapse <date time> - <name>, in the chosen folder")
            await c.wait(lambda e: e.get("type") == "tl_frame", 15, m)

            # while running: Snap's shutter / SAVE TO / new session wait; settings queued
            m2 = c.mark()
            await c.send({"type": "capture"})
            n1 = await c.wait(lambda e: e.get("type") == "notice" and "Pause it" in e.get("message", ""), 5, m2)
            check(n1 is not None, "running: Snap's shutter refused with a notice")
            await c.send({"type": "set_destination", "mode": "card" if mode != "card" else "both"})
            d = await c.wait(lambda e: e.get("type") == "destination", 5, m2)
            check(d is not None and d["mode"] == mode, "running: SAVE TO unchanged (window told the current mode)")
            await c.send({"type": "new_session"})
            n3 = await c.wait(lambda e: e.get("type") == "notice" and "new Snap session" in e.get("message", ""), 5, m2)
            check(n3 is not None, "running: new Snap session refused")
            await c.send({"type": "set_camera_setting", "name": "iso", "value": "200"})
            q = await c.wait(lambda e: e.get("type") == "tl_settings_queue" and e.get("items"), 5, m2)
            check(q is not None, "running: setting change queued between frames")
            ch = await c.wait(lambda e: e.get("type") == "setting_changed" and e.get("name") == "iso", 15, m2)
            check(ch is not None and str(ch.get("value")) == "200", "queued setting reached the camera")

            done = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "idle"
                                and (e.get("session") or {}).get("frames") == 4, 40, m)
            check(done is not None, "finished by itself after 4 frames")
            frames = sorted(p.name for p in folder.iterdir() if p.is_file())
            jpgs = [f for f in frames if f.lower().endswith(".jpg")]
            check(len(jpgs) == 4, f"4 JPEG frames in the timelapse folder: {jpgs}")
            if mode == "computer":
                check(jpgs == [f"TL_{i:06d}.JPG" for i in range(1, 5)], "frames named TL_000001...")
            check((folder / ".tetherlapse" / "session.json").exists(), "session record saved")
            check(not [f for f in snap_files() if "TL_" in f], "no timelapse frame in Snap's session folder")

            # pictures
            code, data = http(f"/tl/{sid}/thumb/1.jpg")
            check(code == 200 and data[:2] == b"\xff\xd8", "frame thumbnail over HTTP")
            code, data = http(f"/tl/{sid}/preview/2.jpg?max=800")
            check(code == 200 and data[:2] == b"\xff\xd8", "frame preview over HTTP")
            code, _ = http(f"/tl/{sid}/full/99.jpg")
            check(code == 404, "missing frame -> 404")

            # --- second run: pause lets Snap shoot normally; resume; stop
            sched2 = dict(sched, stop={"mode": "manual"})
            await c.send({"type": "tl_set_prefs", "prefs": {"schedule": sched2, "sessionLabel": ""}})
            m = c.mark()
            await c.send({"type": "tl_start"})
            st = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "shooting", 10, m)
            folder2 = Path(st["session"]["folder"]) if st else Path("/nonexistent")
            await c.wait(lambda e: e.get("type") == "tl_frame", 15, m)
            await c.send({"type": "tl_pause"})
            await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "paused", 10, m)
            await asyncio.sleep(3)  # let a frame in flight land
            m3 = c.mark()
            before = snap_files()
            await c.send({"type": "capture"})
            got = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 20, m3)
            await asyncio.sleep(1)
            new = [f for f in snap_files() if f not in before]
            check(got is not None and new and all(f.startswith("Snap Session") for f in new),
                  f"paused: Snap's shutter works, shot saved in Snap's session ({new})")
            n_paused = len([p for p in folder2.iterdir() if p.suffix.lower() == ".jpg"])
            await c.send({"type": "tl_resume"})
            await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "shooting", 10, m3)
            await c.wait(lambda e: e.get("type") == "tl_frame" and e.get("count", 0) > n_paused, 15, m3)
            await c.send({"type": "tl_stop"})
            fin = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "idle", 15, m3)
            check(fin is not None and "Stopped" in (fin.get("reason") or ""), "stopped")
            await asyncio.sleep(2)
            jp2 = sorted(p.name for p in folder2.iterdir() if p.suffix.lower() == ".jpg")
            if mode == "computer":
                check(jp2[:2] == ["TL_000001.JPG", "TL_000002.JPG"],
                      f"second timelapse starts again at TL_000001 in its own folder ({jp2[:3]})")

            # --- review + export
            m = c.mark()
            await c.send({"type": "tl_list_sessions"})
            ls = await c.wait(lambda e: e.get("type") == "tl_sessions", 10, m)
            check(ls is not None and len(ls["sessions"]) >= 2, f"review: {len(ls['sessions']) if ls else 0} sessions listed")
            await c.send({"type": "tl_open_session", "folder": str(folder)})
            rv = await c.wait(lambda e: e.get("type") == "tl_review", 10, m)
            check(rv is not None and len(rv["frames"]) == 4 and {rv.get("width"), rv.get("height")} == {1200, 1800}, "review: session opened (4 frames, size)")
            code, data = http(f"/tl/{sid}/play/3.jpg")
            check(code == 200 and data[:2] == b"\xff\xd8", "player frame over HTTP")
            for fmt in ("h264", "jpegseq"):
                m = c.mark()
                await c.send({"type": "tl_export", "sid": sid, "settings": {"format": fmt, "fps": 24, "size": "hd",
                                                                         "frame": "keep", "every": 1}})
                ex = await c.wait(lambda e: e.get("type") == "tl_export_done", 90, m)
                ok = ex is not None and ex["ok"] and ex.get("path") and Path(ex["path"]).exists()
                check(ok, f"export {fmt}: {ex and ex.get('message')}")
            # --- import a folder of camera photos
            imp = Path("/tmp/tl dest/camera card/DCIM/100ND810")
            imp.mkdir(parents=True, exist_ok=True)
            for f in sorted(folder.glob("*.JPG")):
                (imp / f"DSC_{1000 + int(re.sub(r'[^0-9]', '', f.stem) or 0) % 1000:04d}.JPG").write_bytes(f.read_bytes())
            m = c.mark()
            await c.send({"type": "tl_open_session", "folder": str(imp.parent.parent)})
            rv = await c.wait(lambda e: e.get("type") == "tl_review", 30, m)
            check(rv is not None and rv.get("imported") and len(rv["frames"]) == 4, "import: camera's own photos opened")

            # --- mode off again: silent, Snap's shots as usual
            await c.send({"type": "tl_mode", "on": False})
            await asyncio.sleep(1)
            m = c.mark()
            await c.send({"type": "capture"})
            got = await c.wait(lambda e: e.get("type") == "file_received" and not e.get("isRaw"), 20, m)
            await asyncio.sleep(1.5)
            check(got is not None and not [e for e in c.events[m:] if str(e.get("type", "")).startswith("tl_")],
                  "mode off again: Snap shot, no TimeLapse events")

            # quit the usual way
            await c.send({"type": "quit_app"})
            q = await c.wait(lambda e: e.get("type") == "quit_done", 30)
            check(q is not None, "quit_done")
    finally:
        try:
            svc.wait(20)
        except subprocess.TimeoutExpired:
            svc.kill()
    text = Path(log).read_text()
    leaks = [ln for ln in text.splitlines() if ("Bridge east" in ln or "My Timelapses" in ln or "camera card" in ln)
             and re.search(r"\[(timelapse|session|export|tl_worker|tl_main)\]", ln)]
    check(not leaks, f"TimeLapse log lines carry no folder names ({leaks[:2]})")
    slog = (folder / ".tetherlapse" / "session.log")
    check(slog.exists() and "/tmp/" not in slog.read_text(), "session diary: no paths")


async def crash_resume():
    """The engine dies while a timelapse runs: the next launch offers to carry
    on, and does so by itself after the wait; quitting normally only offers."""
    print("== crash -> resume")
    svc = start("/tmp/tl_engine_crash1.log")
    os.environ["FAKE_TL_AUTO_RESUME"] = "4"
    folder = None
    try:
        await asyncio.sleep(4)
        port = json.loads(http("/service.json")[1])["wsPort"]
        async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
            c = Client(ws)
            await c.wait(lambda e: e.get("type") == "camera_status" and e.get("status") == "READY")
            await c.send({"type": "set_destination", "mode": "computer"})
            await c.send({"type": "tl_mode", "on": True})
            await c.send({"type": "tl_start", "prefs": {"schedule": {"interval": 3, "start": {"mode": "now"},
                                                                     "stop": {"mode": "manual"}}}})
            st = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "shooting", 10)
            folder = Path(st["session"]["folder"]) if st else None
            await c.wait(lambda e: e.get("type") == "tl_frame" and e.get("count", 0) >= 2, 20)
    finally:
        svc.kill()   # a crash: no clean exit
        svc.wait(10)
    n_before = len(list(folder.glob("*.JPG"))) if folder else 0
    # relaunch without wiping anything
    env = dict(os.environ, FAKE_CAM_DIR=str(CAM), FAKE_DEST=str(DEST), HOME=str(HOME),
               FAKE_W="1800", FAKE_H="1200", FAKE_WRITE_MS="100", FAKE_XFER_MS="40", FAKE_BUSY_MS="60",
               FAKE_HOLD="1", FAKE_RAW_IDLE="0.5", FAKE_HAS_SETTINGS="1", FAKE_START="500")
    svc = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                           stdout=open("/tmp/tl_engine_crash2.log", "w"), stderr=subprocess.STDOUT)
    try:
        await asyncio.sleep(4)
        port = json.loads(http("/service.json")[1])["wsPort"]
        async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
            c = Client(ws)
            await c.send({"type": "set_destination", "mode": "computer"})
            await c.send({"type": "tl_status"})
            offer = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("resumeOffer"), 10)
            check(offer is not None and offer["resumeOffer"]["crashed"] and offer["resumeOffer"]["autoAt"],
                  "after a crash: the window is offered to carry on (automatically after the wait)")
            res = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("state") == "shooting", 20)
            check(res is not None and res["session"]["folder"] == str(folder), "carried on by itself, same folder")
            await c.wait(lambda e: e.get("type") == "tl_frame", 20)
            for _ in range(30):              # a busy machine may take a few seconds per frame
                jp = sorted(p.name for p in folder.glob("*.JPG"))
                if len(jp) > n_before:
                    break
                await asyncio.sleep(0.5)
            check(len(jp) > n_before and jp[-1] == f"TL_{len(jp):06d}.JPG", f"numbering carries on ({jp[-2:]})")
            await c.send({"type": "quit_app"})
            await c.wait(lambda e: e.get("type") == "quit_done", 30)
        svc.wait(20)
        # quit normally while on: next launch only offers (no automatic start)
        svc = subprocess.Popen([sys.executable, str(HERE / "run_fake_service.py")], env=env,
                               stdout=open("/tmp/tl_engine_crash3.log", "w"), stderr=subprocess.STDOUT)
        await asyncio.sleep(4)
        port = json.loads(http("/service.json")[1])["wsPort"]
        async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
            c = Client(ws)
            await c.send({"type": "tl_status"})
            offer = await c.wait(lambda e: e.get("type") == "tl_state" and e.get("resumeOffer"), 10)
            check(offer is not None and not offer["resumeOffer"]["crashed"] and not offer["resumeOffer"]["autoAt"],
                  "after quitting during a timelapse: offered, not started by itself")
            await asyncio.sleep(6)
            check(c.last_state().get("state") == "idle", "still waiting for an answer")
            m = c.mark()
            await c.send({"type": "tl_dismiss_resume"})
            st = await c.wait(lambda e: e.get("type") == "tl_state" and not e.get("resumeOffer"), 10, m)
            check(st is not None, "Not now: offer gone")
            await c.send({"type": "quit_app"})
            await c.wait(lambda e: e.get("type") == "quit_done", 30)
    finally:
        try:
            svc.wait(20)
        except subprocess.TimeoutExpired:
            svc.kill()
        os.environ.pop("FAKE_TL_AUTO_RESUME", None)


modes = sys.argv[1:] or ["computer", "card", "both"]
for md in modes:
    asyncio.run(run(md))
asyncio.run(crash_resume())
print("\nALL PASSED" if not failures else f"\n{len(failures)} FAILED:\n  " + "\n  ".join(failures))
sys.exit(1 if failures else 0)
