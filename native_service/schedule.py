"""
Timelapse schedule maths (pure functions, no camera, no threads).

A schedule is a plain dict (it's saved in prefs and in each session):

  {
    "interval": 10.0,                                  # seconds between frames
    "start": {"mode": "now"} | {"mode": "at", "at": "2026-09-29T06:00"},
    "stop":  {"mode": "manual"}
           | {"mode": "frames", "frames": 900}
           | {"mode": "at", "at": "2026-10-02T20:00"}
           | {"mode": "duration", "hours": 48},
    "windows": {"enabled": true,
                "ranges": [{"start": "06:00", "end": "20:00"}],   # end <= start: runs past midnight
                "days": [0, 1, 2, 3, 4, 5, 6]}                     # Mon=0 ... Sun=6 (day a range STARTS)
  }

All times are the Mac's local time.
"""
from __future__ import annotations

import datetime as dt
import math
import re

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

DEFAULT = {
    "interval": 10.0,
    "start": {"mode": "now"},
    "stop": {"mode": "manual"},
    "windows": {"enabled": False, "ranges": [{"start": "06:00", "end": "20:00"}], "days": [0, 1, 2, 3, 4, 5, 6]},
}

_HHMM = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def parse_hhmm(s: str) -> int | None:
    """'06:30' -> minutes after midnight (0..1439); '24:00' -> 1440."""
    m = _HHMM.match(str(s or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if mi > 59 or h > 24 or (h == 24 and mi):
        return None
    return h * 60 + mi


def parse_local(s: str) -> float | None:
    """'2026-09-29T06:00' (local time) -> timestamp."""
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(str(s).strip().replace(" ", "T")).timestamp()
    except ValueError:
        return None


def normalize(spec: dict | None) -> dict:
    """Fill in anything missing with defaults (never raises)."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULT.items()}
    out["windows"] = {**DEFAULT["windows"], "ranges": list(DEFAULT["windows"]["ranges"]),
                      "days": list(DEFAULT["windows"]["days"])}
    if not isinstance(spec, dict):
        return out
    try:
        out["interval"] = float(spec.get("interval", out["interval"]))
    except (TypeError, ValueError):
        pass
    for key in ("start", "stop"):
        if isinstance(spec.get(key), dict):
            out[key] = dict(spec[key])
    w = spec.get("windows")
    if isinstance(w, dict):
        out["windows"]["enabled"] = bool(w.get("enabled", False))
        if isinstance(w.get("ranges"), list):
            out["windows"]["ranges"] = [dict(r) for r in w["ranges"] if isinstance(r, dict)][:4]
        if isinstance(w.get("days"), list):
            out["windows"]["days"] = sorted({int(d) for d in w["days"] if str(d).lstrip("-").isdigit() and 0 <= int(d) <= 6})
    return out


def validate(spec: dict, now: float, min_interval: float) -> list[str]:
    """Problems that must be fixed before starting (empty list = OK)."""
    errs = []
    iv = spec.get("interval", 0)
    if not isinstance(iv, (int, float)) or not math.isfinite(iv) or iv <= 0:
        errs.append("Set an interval between frames.")
    elif iv + 1e-6 < min_interval:
        errs.append(f"The interval ({fmt_duration(iv)}) is shorter than this camera needs per frame "
                    f"({fmt_duration(min_interval)}). Set {fmt_duration(min_interval)} or longer.")
    st = spec.get("start", {})
    if st.get("mode") == "at":
        t = parse_local(st.get("at"))
        if t is None:
            errs.append("The start time isn't a valid date and time.")
    sp = spec.get("stop", {})
    mode = sp.get("mode")
    if mode == "frames":
        try:
            if int(sp.get("frames", 0)) < 1:
                errs.append("Stop after how many frames? (1 or more)")
        except (TypeError, ValueError):
            errs.append("Stop after how many frames? (1 or more)")
    elif mode == "at":
        t = parse_local(sp.get("at"))
        if t is None:
            errs.append("The stop time isn't a valid date and time.")
        elif t <= now:
            errs.append("The stop time is in the past.")
        else:
            s0 = parse_local(st.get("at")) if st.get("mode") == "at" else now
            if s0 is not None and t <= s0:
                errs.append("The stop time is before the start time.")
    elif mode == "duration":
        try:
            if float(sp.get("hours", 0)) <= 0:
                errs.append("Stop after how long? (more than 0 hours)")
        except (TypeError, ValueError):
            errs.append("Stop after how long? (more than 0 hours)")
    w = spec.get("windows", {})
    if w.get("enabled"):
        if not w.get("ranges"):
            errs.append("Add at least one shooting window, or turn shooting windows off.")
        for r in w.get("ranges", []):
            a, b = parse_hhmm(r.get("start")), parse_hhmm(r.get("end"))
            if a is None or b is None:
                errs.append(f"Shooting window {r.get('start')}–{r.get('end')} isn't valid (use HH:MM).")
        if not w.get("days"):
            errs.append("Pick at least one day for the shooting windows.")
    return errs


def _spans(spec: dict, now: float, days_back: int = 1, days_fwd: int = 9) -> list[tuple[float, float]]:
    """Active (start, end) timestamps around `now`, merged and sorted."""
    w = spec.get("windows", {})
    today = dt.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    days = set(w.get("days", range(7)))
    spans = []
    for off in range(-days_back, days_fwd + 1):
        day = today + dt.timedelta(days=off)
        if day.weekday() not in days:
            continue
        for r in w.get("ranges", []):
            a, b = parse_hhmm(r.get("start")), parse_hhmm(r.get("end"))
            if a is None or b is None:
                continue
            length = (b - a) % 1440 or 1440  # equal start/end = the whole day
            s = day + dt.timedelta(minutes=a)
            e = s + dt.timedelta(minutes=length)
            spans.append((s.timestamp(), e.timestamp()))
    spans.sort()
    merged: list[list[float]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def window_status(spec: dict, now: float) -> tuple[bool, float | None]:
    """(inside a shooting window now?, when that changes -- None = never)."""
    w = spec.get("windows", {})
    if not w.get("enabled"):
        return True, None
    spans = _spans(spec, now)
    for s, e in spans:
        if s <= now < e:
            return True, e
        if s > now:
            return False, s
    return False, None


def stop_time(spec: dict, started_at: float | None) -> float | None:
    sp = spec.get("stop", {})
    if sp.get("mode") == "at":
        return parse_local(sp.get("at"))
    if sp.get("mode") == "duration" and started_at is not None:
        try:
            return started_at + float(sp.get("hours", 0)) * 3600.0
        except (TypeError, ValueError):
            return None
    return None


def stop_frames(spec: dict) -> int | None:
    sp = spec.get("stop", {})
    if sp.get("mode") == "frames":
        try:
            return max(1, int(sp.get("frames", 0)))
        except (TypeError, ValueError):
            return None
    return None


def start_time(spec: dict, now: float) -> float:
    st = spec.get("start", {})
    if st.get("mode") == "at":
        t = parse_local(st.get("at"))
        if t is not None and t > now:
            return t
    return now


def estimate_frames(spec: dict, now: float, horizon_days: int = 30) -> int | None:
    """Frames the schedule will take in total (None = open-ended)."""
    nf = stop_frames(spec)
    if nf is not None:
        return nf
    t0 = start_time(spec, now)
    t1 = stop_time(spec, t0)
    if t1 is None:
        return None
    return max(0, int(active_seconds(spec, t0, t1) // max(0.1, float(spec.get("interval", 10)))) + 1)


def active_seconds(spec: dict, t0: float, t1: float) -> float:
    """Seconds between t0 and t1 that fall inside shooting windows."""
    if t1 <= t0:
        return 0.0
    w = spec.get("windows", {})
    if not w.get("enabled"):
        return t1 - t0
    total = 0.0
    days = int((t1 - t0) // 86400) + 3
    for s, e in _spans(spec, t0, days_back=1, days_fwd=days):
        a, b = max(s, t0), min(e, t1)
        if b > a:
            total += b - a
    return total


def fmt_duration(sec: float) -> str:
    sec = float(sec)
    if sec < 1:
        return f"{sec:.2f} s"
    if sec < 60:
        return f"{sec:g} s" if sec != int(sec) else f"{int(sec)} s"
    m, s = divmod(int(round(sec)), 60)
    if m < 60:
        return f"{m} min" + (f" {s} s" if s else "")
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h" + (f" {m} min" if m else "")
    d, h = divmod(h, 24)
    return f"{d} d" + (f" {h} h" if h else "")


def describe(spec: dict) -> str:
    """One line, e.g. 'every 10 s · 06:00–20:00 Mon–Fri · stop after 900 frames'."""
    parts = [f"every {fmt_duration(spec.get('interval', 10))}"]
    w = spec.get("windows", {})
    if w.get("enabled"):
        rs = ", ".join(f"{r.get('start')}–{r.get('end')}" for r in w.get("ranges", []))
        d = w.get("days", [])
        dn = "every day" if len(d) == 7 else ("Mon–Fri" if d == [0, 1, 2, 3, 4] else
                                               ("Sat–Sun" if d == [5, 6] else " ".join(DAY_NAMES[i] for i in d)))
        parts.append(f"{rs} {dn}")
    sp = spec.get("stop", {})
    if sp.get("mode") == "frames":
        parts.append(f"stop after {sp.get('frames')} frames")
    elif sp.get("mode") == "at":
        parts.append(f"stop at {str(sp.get('at')).replace('T', ' ')}")
    elif sp.get("mode") == "duration":
        parts.append(f"stop after {fmt_duration(float(sp.get('hours', 0)) * 3600)}")
    return " · ".join(parts)
