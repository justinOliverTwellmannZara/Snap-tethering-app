"""
Snap's TimeLapse Mode: the timelapse controller (from TetherLapse 0.3).
Decides when to fire, keeps the session on disk, queues camera-setting
changes so they land between frames, watches disk space, and offers to
resume a session after a crash or restart.

It never talks to the camera directly. Shots and setting changes go through
Snap's camera thread (worker.submit), and it learns what happened from the
events that thread sends to the window (see tl_worker.TimelapseWorker._emit).

Snap's rules come first: while no timelapse is running, every shot is an
ordinary Snap shot (named and saved the way Snap does it); only frames of a
running timelapse are named TL_000001... and saved in the timelapse folder.
Nothing is sent to the window unless TimeLapse Mode is on, a timelapse is
running, or the window asked.

States:
    idle      no timelapse running (test shots allowed)
    armed     started, waiting for the start time
    shooting  firing frames on the interval
    waiting   outside the daily shooting windows (camera idle)
    paused    paused by you (or by a full disk)
"""
from __future__ import annotations

import base64
import json
import logging
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime
from pathlib import Path

import tl_config as config
import schedule as sched
from session_store import Session, is_session_folder, public_frame
from tl_names import no_names

log = logging.getLogger("timelapse")


ACTIVE_STATES = ("armed", "shooting", "waiting", "paused")
RUNNING_STATES = ("armed", "shooting", "waiting")
RAW_EXT = (".nef", ".nrw")


# ------------------------------------------------------------------ prefs (remembered between launches)


def _snap_base() -> str:
    """Where Snap's sessions go now (Settings > General), for SAME AS SNAP."""
    try:
        import snap_settings
        return str(snap_settings._state["values"].get("sessionBase") or config.DEFAULT_DESTINATION)
    except Exception:
        return str(config.DEFAULT_DESTINATION)

def _prefs_path() -> Path:
    return config.SUPPORT_DIR / "prefs.json"


def load_prefs() -> dict:
    p = {"destination": _snap_base(), "sessionLabel": "",
         "schedule": sched.normalize(None), "ui": {}}
    try:
        data = json.loads(_prefs_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if isinstance(data.get("destination"), str) and data["destination"].strip():
                p["destination"] = data["destination"]
            if isinstance(data.get("sessionLabel"), str):
                p["sessionLabel"] = data["sessionLabel"]
            p["schedule"] = sched.normalize(data.get("schedule"))
            if isinstance(data.get("ui"), dict):
                p["ui"] = data["ui"]
    except (OSError, ValueError):
        pass
    return p


def save_prefs(p: dict):
    try:
        config.SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _prefs_path().with_suffix(".part")
        tmp.write_text(json.dumps(p, indent=1), encoding="utf-8")
        os.replace(tmp, _prefs_path())
    except OSError as e:
        log.warning("prefs not saved (%s)", e)


def _active_pointer() -> Path:
    return config.SUPPORT_DIR / "active_session.json"


# ------------------------------------------------------------------ small helpers

def shutter_seconds(v) -> float | None:
    """'1/250' -> 0.004, '2.5' / '2.5s' / '30"' -> seconds; Bulb/Time -> None."""
    if v is None:
        return None
    s = str(v).strip().lower().rstrip("s\"").strip()
    try:
        if "/" in s:
            a, b = s.split("/", 1)
            return float(a) / float(b)
        return float(s)
    except (ValueError, ZeroDivisionError):
        return None


def _setting_value(settings: dict, *names):
    for n in names:
        s = settings.get(n)
        if s is not None:
            return s.get("current")
    return None


def camera_support(model: str | None) -> dict:
    """How well-tested this camera body is with the CameraTether engine."""
    m = (model or "").upper().replace(" ", "")
    table = [
        ("D810", "verified", "Verified (CameraTether)"),
        ("Z7", "verified", "Verified (CameraTether)"),
        ("D500", "test", "Test body — being verified"),
        ("Z8", "expected", "Untested — expected to work like the Z7"),
    ]
    for key, level, label in table:
        if re.search(key + r"(?!\d)", m) and not (key == "Z7" and "Z7II" in m):
            return {"level": level, "label": label}
    if "Z7II" in m or "Z6" in m or "Z9" in m:
        return {"level": "expected", "label": "Untested — same Nikon Z family as the Z7"}
    if "NIKON" in m:
        return {"level": "unknown", "label": "Not on the tested list — Nikon, may work"}
    return {"level": "unknown", "label": "Not on the tested list"}


def _disk_free(path: Path) -> tuple[int, int] | None:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        u = shutil.disk_usage(p)
        return u.free, u.total
    except OSError:
        return None


# ------------------------------------------------------------------ the controller

class TimelapseController:
    def __init__(self, emit):
        self._emit_raw = emit                 # (event) -> window, thread-safe
        self.worker = None
        self.prefs = load_prefs()
        no_names(self.prefs.get("sessionLabel"), self.prefs.get("destination"))
        self._lock = threading.RLock()
        self._events: "queue.Queue[dict]" = queue.Queue()
        self._running = False
        self._thread: threading.Thread | None = None

        self.state = "idle"
        self.session: Session | None = None       # running, or the one just finished
        self.known: dict[str, Session] = {}       # sid -> session (for image URLs)
        self.reason = ""                          # why paused / finished
        self.connected = False
        self.model: str | None = None
        self.battery = None
        self.capabilities: dict = {}
        self.settings: dict[str, dict] = {}      # name -> CameraTether settings item

        self.in_flight: dict | None = None
        self.cycle_times: deque = deque(maxlen=8)
        self.expect_raw = True
        self.anchor: float | None = None
        self.slot = 0
        self.next_fire: float | None = None
        self.start_at: float | None = None
        self.window_change: float | None = None
        self.setq: list[dict] = []
        self.test_count = 0
        self.last_test: dict | None = None
        self.resume_offer: dict | None = None
        self.disk: dict = {}
        self._disk_warned = ""
        self._last_disk = 0.0
        self._last_battery = 0.0
        self._battery_warned = False
        self._last_state_emit = 0.0
        self._not_connected_logged = False
        self._pending_finish: str | None = None
        self.last_fire_at: float | None = None
        self.export_job = None
        self._play_gen: dict | None = None
        self.mode_on = False                      # the window is in TimeLapse Mode
        self._target: Session | None = None       # shots go to this timelapse (None = Snap's way)
        self._in_handle = 0                       # answering the window: always send

    # ================================================================ lifecycle
    def attach(self, worker):
        self.worker = worker

    def start(self):
        self._running = True
        self._check_for_resume()
        self._thread = threading.Thread(target=self._loop, name="Timelapse", daemon=True)
        self._thread.start()

    def shutdown(self):
        """App quitting: remember where we were (the next launch offers to resume)."""
        if getattr(self, "_shut", False):
            return
        self._shut = True
        self._running = False
        with self._lock:
            s = self.session
            if s is not None and self.state in ACTIVE_STATES:
                s.clean_exit = True
                s.state = self.state
                s.log_line(f"App quit while the timelapse was {self.state} ({len(s.frames)} frames). "
                           "It can be resumed at the next launch.")
                s.save()
                log.info("quitting with the timelapse %s -- next launch offers to resume", self.state)

    # ================================================================ events from the camera engine
    def on_worker_event(self, ev: dict):
        """Called on the camera/preview threads: just queue it."""
        if ev.get("type") in ("preview_ready", "thumbnail", "preview_ready_from_gallery", "gallery"):
            return
        self._events.put(ev)

    def frame_namer(self) -> str | None:
        """Camera thread, each new shot from the camera's memory: a frame name
        while a timelapse runs, None = Snap names it (lock-free on purpose:
        Snap's shooting never waits for the timelapse)."""
        s = self._target
        if s is None:
            return None
        fl = self.in_flight
        if fl is not None and fl.get("test"):
            return None
        return s.allocate_base()

    def dest_for_new_shot(self) -> Path | None:
        """Where a new shot is saved: the timelapse folder, or None = Snap's folder."""
        s = self._target
        return s.folder if s is not None else None

    def running(self) -> bool:
        """Frames are being taken (Snap's own shutter, live view... wait)."""
        return self.state in RUNNING_STATES

    def _retarget(self):
        fl = self.in_flight
        busy = fl is not None and not fl.get("test")
        self._target = self.session if (self.session is not None and
                                        (self.state in RUNNING_STATES or
                                         (self.state == "paused" and busy))) else None

    def _quiet(self) -> bool:
        return not self.mode_on and self.state not in ACTIVE_STATES and not self._in_handle

    # ================================================================ main loop
    def _loop(self):
        while self._running:
            try:
                ev = self._events.get(timeout=0.1)
            except queue.Empty:
                ev = None
            try:
                with self._lock:
                    if ev is not None:
                        self._handle_event(ev)
                        while True:  # everything else already waiting
                            try:
                                self._handle_event(self._events.get_nowait())
                            except queue.Empty:
                                break
                    self._tick()
            except Exception:
                log.error("timelapse loop error:\n%s", traceback.format_exc())
                time.sleep(0.5)

    # ---------------------------------------------------------------- engine events
    def _handle_event(self, ev: dict):
        t = ev.get("type")
        if t == "camera_status":
            st = ev.get("status")
            was = self.connected
            self.connected = st == "READY"
            if ev.get("model"):
                self.model = ev["model"]
            if ev.get("battery") is not None:
                self.battery = ev["battery"]
            if st == "DISCONNECTED" and was:
                self._session_log("Camera disconnected — waiting for it to come back.")
                self._notice("warn", "Camera disconnected. The timelapse waits and carries on when it's back."
                             if self.state in ACTIVE_STATES else "Camera disconnected.")
            elif st == "READY" and not was:
                self._not_connected_logged = False
                if self.state in ACTIVE_STATES:
                    self._session_log(f"Camera connected ({self.model}).")
                    self._notice("ok", "Camera is back — carrying on.")
            self._emit_camera()
            self._emit_state()
        elif t == "tl_capabilities":
            self.capabilities = ev.get("capabilities") or {}
            self._emit_camera()
        elif t == "camera_settings":
            self.settings = {s["name"]: s for s in ev.get("settings") or [] if s.get("name")}
            self._emit_camera()
        elif t == "setting_changed":
            name, value = ev.get("name"), ev.get("value")
            if name in self.settings:
                self.settings[name]["current"] = value
            for item in self.setq:
                if item["name"] == name and item["state"] == "applying":
                    item["state"] = "done"
                    if value is not None and str(value) != str(item["value"]):
                        self._notice("warn", f"{item['label']}: the camera set {value} instead of {item['value']}.")
                    self._session_log(f"Setting {item['label']} -> {value}")
                    break
            self.setq = [i for i in self.setq if i["state"] != "done"]
            self._emit_setq()
            self._emit_camera()
        elif t in ("battery", "camera_health"):
            self.battery = ev.get("level") if t == "battery" else ev.get("battery")
            self._check_battery()
            self._emit_camera()
        elif t == "capture_started":
            if self.in_flight is not None and self.in_flight.get("accepted") is None:
                self.in_flight["accepted"] = time.time()
        elif t == "error":
            msg = str(ev.get("message") or "")
            if self.in_flight is not None and self.in_flight.get("accepted") is None \
                    and msg.startswith("Unable to capture"):
                self._frame_failed(ev.get("detail") or msg)
            for item in self.setq:
                if item["state"] == "applying" and f"'{item['name']}'" in msg:
                    item["state"] = "failed"
                    self._notice("error", f"{item['label']}: {msg}")
                    self._session_log(f"Setting {item['label']} -> {item['value']} FAILED: {msg}")
            self.setq = [i for i in self.setq if i["state"] != "failed"]
            self._emit_setq()
            if self.state in ACTIVE_STATES and self.session is not None:
                self.session.log_line("Camera engine: " + msg)
        elif t == "notice":
            if self.state in ACTIVE_STATES and self.session is not None:
                self.session.log_line("Camera engine: " + str(ev.get("message")))
        elif t == "file_received":
            self._file_received(ev)

    def _file_received(self, ev: dict):
        cap = ev.get("capture") or {}
        base = cap.get("baseName") or ""
        path = Path(str(ev.get("path") or ""))
        is_raw = path.suffix.lower() in RAW_EXT
        now = time.time()
        fl = self.in_flight
        s = self.session
        rec = s.frame_for_base(base, create=False) if s is not None else None
        if rec is None:
            # a frame from the card (camera file name) while the timelapse fires
            ours = s is not None and (s.owns_base(base) or (
                fl is not None and not fl.get("test") and fl.get("frame") is None
                and self.state in ACTIVE_STATES and s.folder == path.parent))
            if not ours:
                # an ordinary Snap shot (or the TimeLapse test shot): Snap handles it
                if fl is not None and fl.get("test"):
                    info = self.last_test if (self.last_test and self.last_test.get("base") == base) else {"base": base}
                    info.update({"captureId": cap.get("captureId"), "t": now})
                    self.last_test = info
                    self._arrival(fl, is_raw, now)
                    if not is_raw:
                        self._emit({"type": "tl_test_frame", "captureId": cap.get("captureId")})
                return
            rec = s.frame_for_base(base)
        first = not rec.get("jpeg") and not rec.get("raw")
        fields = {("raw" if is_raw else "jpeg"): path.name}
        if first:
            fields.update({"base": base, "t": now, "exp": self._exposure_now()})
            if fl is not None and not fl.get("test") and fl.get("frame") is None:
                fl["frame"] = rec
                fields["fired"] = round(fl["fired"], 3)
        s.update_frame(rec, **fields)
        thumb = ev.get("thumbBase64")
        if thumb and not is_raw:
            try:
                s.write_thumb(rec["n"], base64.b64decode(thumb))
            except (ValueError, OSError):
                pass
        if fl is not None and (fl.get("frame") is rec):
            self._arrival(fl, is_raw, now)
        self._emit({"type": "tl_frame", "sid": s.sid, "frame": public_frame(rec), "count": len(s.frames),
                    "first": first})
        if first:
            self._emit_state()

    def _arrival(self, fl: dict, is_raw: bool, now: float):
        if is_raw:
            fl["raw"] = now
        else:
            fl["jpeg"] = now

    def _exposure_now(self) -> dict:
        s = self.settings
        return {k: v for k, v in {
            "shutter": _setting_value(s, "shutterspeed"),
            "aperture": _setting_value(s, "f-number", "aperture"),
            "iso": _setting_value(s, "iso"),
            "program": _setting_value(s, "expprogram"),
        }.items() if v is not None}

    def _frame_failed(self, detail: str):
        fl, self.in_flight = self.in_flight, None
        if fl is None:
            return
        if fl.get("test"):
            self._notice("error", "The test shot failed: " + detail)
            return
        if self.session is not None:
            self.session.failed += 1
            self.session.log_line("Shutter command refused by the camera: " + detail)
            self.session.save()
        self._notice("error", "The camera refused the shutter command (" + detail + ") — trying again next frame.")
        self._emit_state()

    # ---------------------------------------------------------------- the tick
    def _tick(self):
        now = time.time()
        self._check_in_flight(now)
        self._apply_settings(now)
        if now - self._last_disk >= config.DISK_CHECK_SEC:
            self._check_disk(now)
        if self.connected and now - self._last_battery >= 600 and self.in_flight is None and self.worker:
            self._last_battery = now
            self.worker.submit({"type": "get_health"})
        if self.resume_offer and self.resume_offer.get("autoAt") and now >= self.resume_offer["autoAt"] \
                and self.state == "idle":
            folder = self.resume_offer["folder"]
            self._notice("ok", "Resuming the timelapse that was running before the app stopped.")
            self._resume(folder, auto=True)
        self._schedule(now)
        if self.state in ACTIVE_STATES and now - self._last_state_emit >= 1.0:
            self._emit_state()

    def _check_in_flight(self, now: float):
        fl = self.in_flight
        if fl is None:
            return
        got_j, got_r = fl.get("jpeg"), fl.get("raw")
        done = False
        if got_j and got_r:
            done = True
        elif got_r and not got_j and now - got_r > 1.5:
            done = True  # RAW only
        elif got_j and not got_r:
            done = (not self.expect_raw and now - got_j > 1.0) or now - got_j > config.RAW_TRAIL_SEC
        if done:
            self.in_flight = None
            t_end = max(x for x in (got_j, got_r) if x)
            if got_j:
                self.expect_raw = bool(got_r)
            cycle = t_end - fl["fired"]
            self.cycle_times.append(cycle)
            if fl.get("test"):
                self._notice("ok", f"Test shot in: {cycle:.1f} s from shutter to computer.")
            self._emit_state()
            return
        exp = shutter_seconds(fl.get("shutter")) or 0.0
        if now - fl["fired"] > config.FRAME_TIMEOUT_SEC + exp:
            self.in_flight = None
            if fl.get("test"):
                self._notice("error", "The test shot never arrived.")
            elif self.session is not None and fl.get("frame") is None:
                self.session.missed += 1
                self.session.log_line("A frame was fired but never arrived.")
                self.session.save()
                self._notice("warn", "A frame was fired but didn't arrive — counted as missed.")
            self._emit_state()

    def _apply_settings(self, now: float):
        if not self.setq or self.worker is None:
            return
        for item in self.setq:
            if item["state"] == "applying" and now - item["since"] > config.SETTING_APPLY_TIMEOUT_SEC:
                item["state"] = "failed"
                self._notice("error", f"{item['label']}: the camera didn't confirm the change.")
        self.setq = [i for i in self.setq if i["state"] != "failed"]
        if self.in_flight is not None or not self.connected:
            self._emit_setq()
            return  # never while a frame is being taken or transferred
        changed = False
        for item in self.setq:
            if item["state"] == "pending":
                item["state"] = "applying"
                item["since"] = now
                self.worker.submit({"type": "set_camera_setting", "name": item["name"], "value": item["value"]})
                changed = True
        if changed:
            self._emit_setq()

    def _schedule(self, now: float):
        s = self.session
        if s is None or self.state not in ("armed", "shooting", "waiting"):
            return
        spec = s.schedule
        # --- finished?
        stop_n = sched.stop_frames(spec)
        n_frames = len(s.frames)
        if stop_n is not None and n_frames >= stop_n and self.in_flight is None:
            self._finish(f"Done: {n_frames} frames, as planned.")
            return
        t_stop = sched.stop_time(spec, s.started_at or self.start_at)
        if t_stop is not None and now >= t_stop:
            if self.in_flight is None:
                self._finish("Done: reached the stop time.")
            return
        # --- start time
        if self.state == "armed":
            if self.start_at is not None and now < self.start_at:
                return
            self._set_state("shooting")
            s.log_line("Start time reached — shooting.")
        # --- daily windows
        inside, change = sched.window_status(spec, now)
        self.window_change = change
        if not inside:
            if self.state != "waiting":
                self._set_state("waiting")
                self.anchor = None
                self.next_fire = None
                when = datetime.fromtimestamp(change).strftime("%a %H:%M") if change else "—"
                s.log_line(f"Outside the shooting window — camera idle until {when}.")
                self._notice("info", f"Outside the shooting window. Next frame at {when}.")
            return
        if self.state == "waiting":
            self._set_state("shooting")
            s.log_line("Shooting window open — shooting.")
            self._notice("ok", "Shooting window open.")
        if stop_n is not None and n_frames + (1 if self.in_flight else 0) >= stop_n:
            return  # last frame is on its way
        # --- fire on the interval grid
        interval = max(config.ABSOLUTE_MIN_INTERVAL_SEC, float(spec.get("interval", 10)))
        if self.anchor is None:
            self.anchor, self.slot, self.next_fire = now, 0, now
        if now < self.next_fire:
            return
        if not self.connected:
            if not self._not_connected_logged:
                self._not_connected_logged = True
                s.log_line("Frame due but the camera isn't connected.")
            return
        if self.in_flight is not None or any(i["state"] != "done" for i in self.setq):
            return  # previous frame still coming in / settings being applied: fire as soon as ready
        k_now = int(math.floor((now - self.anchor) / interval + 1e-9))
        skipped = max(0, k_now - self.slot)
        if skipped:
            s.skipped_slots += skipped
            s.log_line(f"{skipped} interval slot(s) passed without a frame (camera busy or away).")
        self.slot = k_now + 1
        self.next_fire = self.anchor + self.slot * interval
        self._fire(now)

    def _fire(self, now: float, test: bool = False):
        self.last_fire_at = now if not test else self.last_fire_at
        self.in_flight = {"fired": now, "accepted": None, "frame": None, "test": test,
                          "shutter": _setting_value(self.settings, "shutterspeed")}
        self.worker.submit({"type": "capture"})
        if not test and self.session is not None:
            s = self.session
            if s.started_at is None:
                s.started_at = now
                s.log_line("First frame fired.")
            s.save()
        self._emit_state()

    def _finish(self, reason: str):
        s = self.session
        self.state = "idle"
        self.reason = reason
        self.anchor = self.next_fire = None
        if s is not None:
            s.state = "finished"
            s.ended_at = time.time()
            s.clean_exit = True
            s.log_line(reason)
            s.save()
        try:
            _active_pointer().unlink()
        except OSError:
            pass
        self._notice("ok", reason)
        self._emit_state()

    def _set_state(self, st: str):
        self.state = st
        if self.session is not None:
            self.session.state = st
            self.session.save()
        self._emit_state()

    # ---------------------------------------------------------------- disk / battery
    def _check_disk(self, now: float):
        self._last_disk = now
        folder = self.session.folder if (self.session and self.state in ACTIVE_STATES) \
            else Path(self.prefs["destination"]).expanduser()
        r = _disk_free(folder)
        if r is None:
            self.disk = {}
            return
        free, total = r
        per_frame = self._avg_frame_bytes()
        interval = float((self.session.schedule if self.session and self.state in ACTIVE_STATES
                          else self.prefs["schedule"]).get("interval", 10))
        frames_left = int(max(0, free - config.DISK_STOP_GB * 1e9) // per_frame)
        self.disk = {"free": free, "total": total, "perFrame": per_frame, "framesLeft": frames_left,
                     "secondsLeft": frames_left * interval, "path": str(folder)}
        if self.state not in ACTIVE_STATES:
            return
        gb = free / 1e9
        if gb < config.DISK_STOP_GB and self.state != "paused":
            self._pause("Paused: the disk is nearly full.")
            self._notice("error", "Paused: the disk is nearly full. Free up space, then press Resume.")
            return
        level = ""
        if gb < config.DISK_WARN_GB or frames_left * interval < config.DISK_WARN_HOURS * 3600:
            level = "low"
        if level and self._disk_warned != level:
            self._notice("warn", f"Disk space is getting low: {gb:.0f} GB free, room for about "
                         f"{frames_left} more frames ({sched.fmt_duration(frames_left * interval)} at this interval).")
            if self.session:
                self.session.log_line(f"Disk space low: {gb:.1f} GB free.")
        self._disk_warned = level

    def _avg_frame_bytes(self) -> float:
        s = self.session
        if s is not None and s.frames:
            sizes = []
            for r in s.frames[-5:]:
                b = 0
                for k in ("jpeg", "raw"):
                    if r.get(k):
                        try:
                            b += os.path.getsize(s.folder / r[k])
                        except OSError:
                            pass
                if b:
                    sizes.append(b)
            if sizes:
                return max(1e6, sum(sizes) / len(sizes))
        return 75e6  # a 36-46 MP RAW + fine JPEG

    def _check_battery(self):
        m = re.search(r"(\d+)", str(self.battery or ""))
        if not m:
            return
        pct = int(m.group(1))
        if pct <= 20 and not self._battery_warned and self.state in ACTIVE_STATES:
            self._battery_warned = True
            self._notice("warn", f"Camera battery at {pct}%. For long timelapses use the camera's AC adapter.")
            if self.session:
                self.session.log_line(f"Camera battery low: {pct}%.")
        elif pct > 30:
            self._battery_warned = False

    # ---------------------------------------------------------------- resume after a crash / restart
    def _check_for_resume(self):
        p = _active_pointer()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            folder = Path(data["folder"])
        except (OSError, ValueError, KeyError, TypeError):
            return
        if not is_session_folder(folder):
            return
        no_names(folder.name, str(folder))
        try:
            s = Session.load(folder)
        except Exception:
            log.error("couldn't read the session to resume:\n%s", traceback.format_exc())
            return
        no_names(s.name)
        if s.state not in ACTIVE_STATES:
            return
        crashed = not s.clean_exit
        auto = crashed and s.state != "paused"
        self.resume_offer = {
            "folder": str(folder), "name": s.name, "frames": len(s.frames), "state": s.state,
            "crashed": crashed, "autoAt": time.time() + config.AUTO_RESUME_SEC if auto else None,
            "schedule": sched.describe(s.schedule),
        }
        log.info("found an unfinished timelapse (%s, %d frames, %s) -- offering to resume%s", s.name,
                 len(s.frames), "stopped unexpectedly" if crashed else "app was quit",
                 f" (automatically in {config.AUTO_RESUME_SEC} s)" if auto else "")

    def _resume(self, folder: str, auto: bool = False):
        self.resume_offer = None
        try:
            s = Session.load(Path(folder))
        except Exception as e:
            self._notice("error", f"Couldn't open that session to resume it ({e}).")
            self._emit_state()
            return
        prev = s.state if s.state in ACTIVE_STATES else "shooting"
        self._fresh_engine_registry()
        self.session = s
        self.known[s.sid] = s
        s.clean_exit = False
        self.anchor = self.next_fire = None
        self.in_flight = None
        self.start_at = sched.start_time(s.schedule, time.time()) if prev == "armed" else None
        self.state = "paused" if prev == "paused" else ("armed" if prev == "armed" else "shooting")
        s.state = self.state
        self.reason = "Paused." if self.state == "paused" else ""
        s.log_line(("Resumed automatically after the app stopped unexpectedly"
                    if auto else "Resumed") + f" ({len(s.frames)} frames so far).")
        s.save()
        self._write_pointer(s)
        self._emit({"type": "tl_frames", "sid": s.sid, "name": s.name, "frames": s.public_frames()})
        self._emit_state()

    def _fresh_engine_registry(self):
        """Frame names (TL_000001...) repeat from session to session. Snap's
        capture list is NOT cleared (that would empty Snap's filmstrip): the
        worker forgets an old frame of the same name when a new one is named
        (tl_worker.TimelapseWorker._mem_new_shot)."""
        return

    def _write_pointer(self, s: Session):
        try:
            config.SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
            _active_pointer().write_text(json.dumps({"folder": str(s.folder), "sid": s.sid}), encoding="utf-8")
        except OSError as e:
            log.warning("couldn't note the running session (%s)", e)

    # ================================================================ commands from the window
    def handle(self, cmd: dict):
        """Called on the websocket thread."""
        t = cmd.get("type")
        with self._lock:
            self._in_handle += 1
            try:
                if t == "tl_mode":
                    self.mode_on = bool(cmd.get("on"))
                    log.info("TimeLapse Mode %s", "on" if self.mode_on else "off")
                    if self.mode_on:
                        self._check_disk(time.time())
                    self._emit_state()
                elif t == "tl_status":
                    # the window connected: tell it only if there's something to tell
                    if self.state in ACTIVE_STATES or self.resume_offer or self.mode_on:
                        self._emit_state()
                elif t == "tl_hello":
                    self._emit({"type": "tl_prefs", "prefs": self.prefs, "defaults": {
                        "destination": _snap_base()}})
                    self._emit_camera()
                    self._emit_setq()
                    s = self.session
                    if s is not None:
                        self._emit({"type": "tl_frames", "sid": s.sid, "name": s.name, "frames": s.public_frames()})
                    self._check_disk(time.time())
                    self._emit_state()
                elif t == "tl_set_prefs":
                    self._set_prefs(cmd.get("prefs") or {})
                elif t == "tl_start":
                    if cmd.get("prefs"):
                        self._set_prefs(cmd["prefs"], quiet=True)
                    self._start()
                elif t == "tl_pause":
                    if self.state in ("armed", "shooting", "waiting"):
                        self._pause("Paused.")
                elif t == "tl_resume":
                    if self.state == "paused":
                        self.reason = ""
                        self.anchor = None
                        self._set_state("shooting")
                        self.session.log_line("Resumed.")
                elif t == "tl_stop":
                    if self.state in ACTIVE_STATES:
                        self._finish(f"Stopped: {len(self.session.frames)} frames.")
                elif t == "tl_set_interval":
                    self._set_interval_live(cmd.get("interval"))
                elif t == "tl_test_shot":
                    self._test_shot()
                elif t == "tl_set_setting":
                    self._queue_setting(cmd.get("name"), cmd.get("value"))
                elif t == "tl_cancel_setting":
                    self.setq = [i for i in self.setq if not (i["name"] == cmd.get("name") and i["state"] == "pending")]
                    self._emit_setq()
                elif t == "tl_resume_session":
                    self._resume(cmd.get("folder") or (self.resume_offer or {}).get("folder", ""))
                elif t == "tl_dismiss_resume":
                    if self.resume_offer:
                        self._dismiss_resume()
                elif t == "tl_reveal":
                    self._reveal(cmd.get("path"))
                elif t == "tl_list_sessions":
                    self._list_sessions()
                elif t == "tl_open_session":
                    self._open_session(cmd.get("folder") or "")
                elif t == "tl_calculate":
                    self._calculate(cmd)
                elif t == "tl_export":
                    self._export(cmd.get("sid"), cmd.get("settings") or {})
                elif t == "tl_export_cancel":
                    if self.export_job is not None:
                        self.export_job.cancel()
                elif t == "tl_get_frames":
                    s = self.session
                    if s is not None:
                        self._emit({"type": "tl_frames", "sid": s.sid, "name": s.name, "frames": s.public_frames()})
                else:
                    log.info("unknown timelapse command %s", t)
            except Exception as e:
                log.error("command %s failed:\n%s", t, traceback.format_exc())
                self._notice("error", f"Something went wrong ({e}). Details are in the log.")
            finally:
                self._in_handle -= 1

    def _set_prefs(self, p: dict, quiet: bool = False):
        no_names(p.get("sessionLabel"), p.get("destination"))
        if "destination" in p and isinstance(p["destination"], str):
            d = p["destination"].strip()
            if d:
                self.prefs["destination"] = str(Path(d).expanduser())
        if "sessionLabel" in p and isinstance(p["sessionLabel"], str):
            self.prefs["sessionLabel"] = p["sessionLabel"][:80]
        if "schedule" in p:
            self.prefs["schedule"] = sched.normalize(p["schedule"])
        if isinstance(p.get("ui"), dict):
            self.prefs["ui"] = {**self.prefs.get("ui", {}), **p["ui"]}
        save_prefs(self.prefs)
        self._check_disk(time.time())
        if not quiet:
            self._emit({"type": "tl_prefs", "prefs": self.prefs})
        self._emit_state()

    def min_interval(self) -> float:
        exp = shutter_seconds(_setting_value(self.settings, "shutterspeed")) or 0.0
        if self.cycle_times:
            need = max(max(list(self.cycle_times)[-3:]) * config.CYCLE_SAFETY_FACTOR, exp + 1.0)
        else:
            need = exp + config.UNMEASURED_OVERHEAD_SEC
        need = max(config.ABSOLUTE_MIN_INTERVAL_SEC, need)
        return math.ceil(need * 2) / 2.0  # round up to half a second

    def _start(self):
        if self.state in ACTIVE_STATES:
            self._notice("warn", "A timelapse is already running.")
            return
        now = time.time()
        spec = sched.normalize(self.prefs["schedule"])
        errs = sched.validate(spec, now, self.min_interval())
        if not self.connected and spec["start"].get("mode") != "at":
            errs.insert(0, "Connect the camera first (or set a start time to begin later).")
        base = Path(self.prefs["destination"]).expanduser()
        try:
            base.mkdir(parents=True, exist_ok=True)
            probe = base / f".tl-write-test-{os.getpid()}"
            probe.write_bytes(b"ok")
            probe.unlink()
        except OSError as e:
            errs.append(f"Can't save into {base} ({e.strerror or e}). Choose another folder.")
        r = _disk_free(base)
        if r is not None and r[0] / 1e9 < config.DISK_STOP_GB * 2:
            errs.append(f"Only {r[0] / 1e9:.1f} GB free on that disk — not enough for a timelapse.")
        if errs:
            self._emit({"type": "tl_start_refused", "errors": errs})
            return
        label = (self.prefs.get("sessionLabel") or "").strip()
        name = datetime.now().strftime(config.SESSION_NAME_FORMAT) + (f" - {label}" if label else "")
        no_names(label)
        name = re.sub(r'[/:\\]', "-", name)
        folder = base / name
        k = 2
        while folder.exists():
            folder = base / f"{name} ({k})"
            k += 1
        folder.mkdir(parents=True)
        no_names(folder.name, label, str(base))
        s = Session(folder, folder.name, spec)
        s.clean_exit = False
        self._fresh_engine_registry()
        self.session = s
        self.known[s.sid] = s
        self.reason = ""
        self.anchor = self.next_fire = None
        self.in_flight = None
        self.start_at = sched.start_time(spec, now)
        self.state = "armed" if self.start_at > now + 0.5 else "shooting"
        s.state = self.state
        s.log_line(f"Session started: {sched.describe(spec)} · camera {self.model or 'not connected'} · "
                   f"{config.APP_NAME} {config.APP_VERSION}")
        q = _setting_value(self.settings, "imagequality")
        if q is not None and "+" not in str(q):
            self._notice("warn", f"The camera is set to {q}. RAW + JPEG is recommended "
                                 "(the video is made from the JPEGs; the RAWs are for grading).")
        prog = _setting_value(self.settings, "expprogram")
        if prog is not None:
            s.log_line(f"Exposure program: {prog}")
        s.save()
        self._write_pointer(s)
        self.resume_offer = None
        self._emit({"type": "tl_frames", "sid": s.sid, "name": s.name, "frames": []})
        self._notice("ok", "Timelapse started." if self.state == "shooting" else
                     f"Timelapse armed — starts {datetime.fromtimestamp(self.start_at).strftime('%a %H:%M')}.")
        self._emit_state()

    def _pause(self, reason: str):
        self.reason = reason
        self.anchor = None
        self._set_state("paused")
        if self.session:
            self.session.log_line(reason)

    def _set_interval_live(self, value):
        try:
            iv = float(value)
        except (TypeError, ValueError):
            return
        mi = self.min_interval()
        if iv < mi:
            self._notice("warn", f"{sched.fmt_duration(iv)} is shorter than this camera needs "
                                 f"({sched.fmt_duration(mi)}). Using {sched.fmt_duration(mi)}.")
            iv = mi
        self.prefs["schedule"]["interval"] = iv
        save_prefs(self.prefs)
        if self.session is not None and self.state in ACTIVE_STATES:
            self.session.schedule["interval"] = iv
            self.session.log_line(f"Interval changed to {sched.fmt_duration(iv)}.")
            self.session.save()
            if self.state == "shooting" and self.last_fire_at is not None:
                # continue from the last frame on the new spacing
                self.anchor, self.slot = self.last_fire_at, 1
                self.next_fire = self.last_fire_at + iv
            else:
                self.anchor = None
        self._emit({"type": "tl_prefs", "prefs": self.prefs})
        self._emit_state()

    def _test_shot(self):
        if self.state in ACTIVE_STATES:
            self._notice("warn", "Test shots are for before the timelapse — while it runs, every shot is a frame.")
            return
        if not self.connected:
            self._notice("warn", "Connect the camera first.")
            return
        if self.in_flight is not None:
            return
        self._fire(time.time(), test=True)

    def _queue_setting(self, name, value):
        if not name:
            return
        label = (self.settings.get(name) or {}).get("label") or name
        for item in self.setq:
            if item["name"] == name and item["state"] == "pending":
                item["value"] = value
                break
        else:
            self.setq.append({"name": name, "value": value, "label": label, "state": "pending", "since": time.time()})
        if self.in_flight is not None:
            self._session_log(f"Setting {label} -> {value} queued until the frame in progress is in.")
        self._apply_settings(time.time())
        self._emit_setq()

    def _dismiss_resume(self):
        offer, self.resume_offer = self.resume_offer, None
        try:
            s = Session.load(Path(offer["folder"]))
            s.state = "stopped"
            s.clean_exit = True
            s.log_line("Not resumed (dismissed at launch).")
            s.save()
            self.session = s
            self.known[s.sid] = s
            self._emit({"type": "tl_frames", "sid": s.sid, "name": s.name, "frames": s.public_frames()})
        except Exception:
            pass
        try:
            _active_pointer().unlink()
        except OSError:
            pass
        self._emit_state()

    def _reveal(self, path):
        p = Path(str(path or "")).expanduser()
        if not p.exists():
            self._notice("warn", f"{p} doesn't exist yet (it's made when the first photo is saved).")
            return
        if sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/open", "-R", str(p)] if p.is_file() else ["/usr/bin/open", str(p)])

    # ================================================================ review + export
    def _list_sessions(self):
        base = Path(self.prefs["destination"]).expanduser()
        out = []
        seen = set()
        try:
            subs = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
        except OSError:
            subs = []
        for p in subs:
            if not is_session_folder(p):
                continue
            try:
                j = json.loads((p / ".tetherlapse" / "session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            seen.add(str(p))
            live = self.session is not None and self.session.folder == p and self.state in ACTIVE_STATES
            out.append({"folder": str(p), "name": j.get("name") or p.name, "frames": j.get("frameCount"),
                        "created": j.get("created"), "state": "running" if live else j.get("state")})
        for s in self.known.values():
            if str(s.folder) not in seen:
                out.append({"folder": str(s.folder), "name": s.name, "frames": len(s.frames),
                            "created": s.created, "state": s.state})
        self._emit({"type": "tl_sessions", "sessions": out, "base": str(base)})

    def _open_session(self, folder: str):
        p = Path(str(folder)).expanduser()
        no_names(p.name, str(p))
        s = None
        if self.session is not None and self.session.folder == p:
            s = self.session
        else:
            for k in self.known.values():
                if k.folder == p:
                    s = k
                    break
        if s is not None:
            self._emit_review(s)
            return
        if not p.is_dir():
            self._notice("error", f"{p} isn't a folder.")
            return
        if is_session_folder(p):
            try:
                s = Session.load(p)
            except Exception as e:
                self._notice("error", f"Couldn't open {p.name} ({e}).")
                return
            self._opened(s)
            return
        # a folder of photos shot by the camera itself: reading the time out of
        # every photo can take a while, so it happens off to the side
        self._emit({"type": "tl_import_progress", "folder": str(p), "done": 0, "total": 0})

        def run():
            def prog(i, n):
                self._emit_forced({"type": "tl_import_progress", "folder": str(p), "done": i, "total": n})
            try:
                imp = Session.import_folder(p, progress=prog)
            except Exception as e:
                log.error("import failed:\n%s", traceback.format_exc())
                self._emit_forced({"type": "tl_import_progress", "folder": str(p), "error": str(e)})
                self._emit_forced({"type": "tl_notice", "level": "error", "text": f"Couldn't read {p.name} ({e})."})
                return
            with self._lock:
                self._in_handle += 1
                try:
                    no_names(imp.name, str(imp.folder))
                    self._opened(imp)
                finally:
                    self._in_handle -= 1
        threading.Thread(target=run, name="Import", daemon=True).start()

    def _opened(self, s: Session):
        if not s.frames:
            self._emit({"type": "tl_import_progress", "folder": str(s.folder), "error": "no photos"})
            self._notice("warn", f"No photos (JPEG or NEF) found in {s.folder.name}.")
            return
        if s.imported and not os.access(s.folder, os.W_OK):
            # e.g. the camera's card, read-only: exports go next to the timelapses instead
            s.export_dir = Path(self.prefs["destination"]).expanduser() / "Exports" / s.name
        self.known[s.sid] = s
        self._emit_review(s)

    def _emit_review(self, s: Session):
        info = {"type": "tl_review", "sid": s.sid, "name": s.name, "folder": str(s.folder),
                "frames": s.public_frames(), "running": s is self.session and self.state in ACTIVE_STATES,
                "schedule": sched.describe(s.schedule) if s.schedule else "",
                "imported": bool(s.imported), "importInfo": s.import_info or {},
                "exportsDir": str(s.exports_dir)}
        first = next((r for r in s.frames if r.get("jpeg")), None)
        if first:
            try:
                from PIL import Image
                with Image.open(s.folder / first["jpeg"]) as im:
                    w, h = im.size
                    tag = im.getexif().get(0x0112, 1)
                if tag in (6, 8):
                    w, h = h, w
                info.update({"width": w, "height": h})
            except Exception:
                pass
        self._emit(info)
        self._start_play_gen(s)

    def _calculate(self, cmd: dict):
        """'How long should the video be, how long will you shoot, what frame rate?'
        -> the interval (and how many frames that makes). With shooting windows,
        only the hours inside them count."""
        try:
            video = float(cmd.get("videoSec") or 0)
            fps = float(cmd.get("fps") or 24)
            shoot = float(cmd.get("shootSec") or 0)
        except (TypeError, ValueError):
            return
        spec = sched.normalize(cmd.get("schedule") or self.prefs["schedule"])
        res = {"type": "tl_calc", "reqId": cmd.get("reqId"), "ok": False}
        if video <= 0 or fps <= 0 or shoot <= 0:
            res["error"] = "Fill in all three."
            return self._emit(res)
        now = time.time()
        t0 = sched.start_time(spec, now)
        active = sched.active_seconds(spec, t0, t0 + shoot)
        frames = max(2, int(math.ceil(video * fps)))
        if active <= 0:
            res["error"] = "No shooting hours fall inside that time — check the shooting windows."
            return self._emit(res)
        raw = active / (frames - 1)
        interval = raw
        interval = math.floor(interval * 10) / 10.0 if interval < 60 else math.floor(interval)
        mi = self.min_interval()
        res.update({"ok": True, "frames": frames, "activeSec": active, "interval": interval,
                    "minInterval": mi, "windows": bool(spec["windows"].get("enabled"))})
        if interval < mi:
            got = int(active // mi) + 1
            res.update({"ok": False, "interval": mi, "tooFast": True, "framesPossible": got,
                        "videoPossible": got / fps,
                        "error": f"That needs a frame every {sched.fmt_duration(raw)}, but this camera needs "
                                 f"at least {sched.fmt_duration(mi)}. At {sched.fmt_duration(mi)} you'd get "
                                 f"{got} frames = {got / fps:.1f} s of video."})
        self._emit(res)

    def _start_play_gen(self, s: Session):
        """Make the player's small frames in the background (newest session only)."""
        if self._play_gen is not None:
            self._play_gen["stop"] = True
        job = {"stop": False}
        self._play_gen = job

        def run():
            for r in list(s.frames):
                if job["stop"] or not self._running:
                    return
                if not s.play_path(r["n"]).exists():
                    s.ensure_play(r["n"])
                    time.sleep(0.01)
        threading.Thread(target=run, name="PlayFrames", daemon=True).start()

    def _export(self, sid, settings: dict):
        import exporter
        if self.export_job is not None and self.export_job.thread and self.export_job.thread.is_alive():
            self._notice("warn", "An export is already running.")
            return
        s = self.known.get(str(sid or ""))
        if s is None:
            self._notice("error", "Open a session first.")
            return
        job = exporter.ExportJob(s, settings, self._emit_forced)
        self.export_job = job
        s.log_line(f"Export started: {settings}")
        self._emit({"type": "tl_export_started", "id": job.id})
        job.start()

    # ================================================================ to the window
    def _emit(self, ev: dict, force: bool = False):
        if self._quiet() and not force:
            return  # Snap's own mode: TimeLapse stays silent
        ev.setdefault("ts", time.time())
        self._emit_raw(ev)

    def _emit_forced(self, ev: dict):
        self._emit(ev, force=True)

    def _notice(self, level: str, text: str):
        log.info("notice (%s): %s", level, text)
        self._emit({"type": "tl_notice", "level": level, "text": text})

    def _session_log(self, text: str):
        if self.session is not None and self.state in ACTIVE_STATES:
            self.session.log_line(text)

    def _emit_setq(self):
        self._emit({"type": "tl_settings_queue",
                    "items": [{k: i[k] for k in ("name", "value", "label", "state")} for i in self.setq]})

    def _emit_camera(self):
        self._emit({"type": "tl_camera", "connected": self.connected, "model": self.model,
                    "battery": self.battery, "support": camera_support(self.model) if self.model else None,
                    "capabilities": self.capabilities, "settings": list(self.settings.values()),
                    "minInterval": self.min_interval()})

    def state_dict(self) -> dict:
        s = self.session
        now = time.time()
        spec = s.schedule if (s is not None and self.state in ACTIVE_STATES) else self.prefs["schedule"]
        cycles = list(self.cycle_times)
        d = {
            "type": "tl_state", "state": self.state, "reason": self.reason, "now": now,
            "connected": self.connected,
            "interval": float(spec.get("interval", 10)), "schedule": spec, "scheduleText": sched.describe(spec),
            "minInterval": self.min_interval(), "lastCycle": cycles[-1] if cycles else None,
            "cycleMeasured": bool(cycles),
            "nextFireAt": self.next_fire if self.state == "shooting" else None,
            "startAt": self.start_at if self.state == "armed" else None,
            "windowChangeAt": self.window_change if self.state in ("shooting", "waiting") else None,
            "inFlight": self.in_flight is not None,
            "inFlightSince": self.in_flight["fired"] if self.in_flight else None,
            "disk": self.disk, "resumeOffer": self.resume_offer, "battery": self.battery,
            "destination": self.prefs["destination"],
            "estimatedFrames": sched.estimate_frames(spec, now),
        }
        if s is not None:
            d["session"] = {
                "sid": s.sid, "name": s.name, "folder": str(s.folder), "state": s.state,
                "frames": len(s.frames), "missed": s.missed, "skipped": s.skipped_slots, "failed": s.failed,
                "startedAt": s.started_at, "endedAt": s.ended_at, "created": s.created,
                "stopAt": sched.stop_time(s.schedule, s.started_at or self.start_at),
                "stopFrames": sched.stop_frames(s.schedule),
                "active": self.state in ACTIVE_STATES,
            }
        return d

    def _emit_state(self):
        self._retarget()
        self._last_state_emit = time.time()
        if self._quiet():
            return
        self._emit(self.state_dict())

    # ================================================================ images for the HTTP server
    def session_by_sid(self, sid: str) -> Session | None:
        with self._lock:
            return self.known.get(sid)
