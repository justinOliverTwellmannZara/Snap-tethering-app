"""
Snap 5.6 engine settings (Settings window: General / Wireless tabs).

Stored in ~/Library/Application Support/Snap/settings.json. Every value has a
default that is exactly how Snap behaved before 5.6, so an empty file changes
nothing. Commands: settings_get, settings_set {settings: {...}};
event: settings {settings, defaults}.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

import config

log = logging.getLogger("settings")

PATH = Path.home() / "Library" / "Application Support" / "Snap" / "settings.json"

DEFAULTS = {
    # saving & files
    "sessionBase": str(config.DEFAULT_DESTINATION),     # new sessions go here
    "sessionPattern": "Snap Session {date} {time}",     # {date} {time} {job}
    "jobName": "",
    "memoryPrefix": "CT",                               # shots straight to the computer: CT_0001...
    "filePrefix": "",                                   # put before every file name Snap saves
    # shooting & review
    "lcdHoldSec": float(getattr(config, "LCD_REVIEW_HOLD_SEC", 8.0)),
    "ratingsWrite": "both",                             # both | sidecar | embedded
    # quitting
    "copyRawsOnQuit": True,
    # log
    "logLevel": "INFO",                                 # INFO | DEBUG | WARNING
    # wireless timing
    "wlPollSec": 0.25,                                  # TetherGallery: ask for new shots this often
    "wlRetrySec": 3.0,                                  # device gone: try again this often (grows to 15 s)
}

_state = {"destination": None, "main": None, "values": dict(DEFAULTS)}


def _clean_name(s: str) -> str:
    s = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "-", str(s)).strip().strip(".")
    return re.sub(r"\s+", " ", s)[:120]


def _validate(v: dict) -> dict:
    out = dict(_state["values"])
    for k, d in DEFAULTS.items():
        if k not in v:
            continue
        x = v[k]
        try:
            if k == "sessionBase":
                p = Path(str(x)).expanduser()
                out[k] = str(p) if str(x).strip() else DEFAULTS[k]
            elif k in ("sessionPattern",):
                t = str(x).strip()
                out[k] = t if t else DEFAULTS[k]
            elif k == "jobName":
                out[k] = _clean_name(x)
            elif k == "memoryPrefix":
                t = re.sub(r"[^A-Za-z0-9\-]", "", str(x))[:12]
                out[k] = t or "CT"
            elif k == "filePrefix":
                out[k] = re.sub(r"[^A-Za-z0-9 _\-.]", "", str(x))[:24]
            elif k == "lcdHoldSec":
                out[k] = max(0.0, min(60.0, float(x)))
            elif k == "ratingsWrite":
                out[k] = x if x in ("both", "sidecar", "embedded") else "both"
            elif k == "copyRawsOnQuit":
                out[k] = bool(x)
            elif k == "logLevel":
                out[k] = x if x in ("INFO", "DEBUG", "WARNING") else "INFO"
            elif k == "wlPollSec":
                out[k] = max(0.1, min(5.0, float(x)))
            elif k == "wlRetrySec":
                out[k] = max(1.0, min(60.0, float(x)))
        except (TypeError, ValueError):
            pass
    return out


def session_format(values: dict | None = None) -> str:
    """The strftime pattern for new session folder names."""
    v = values or _state["values"]
    job = _clean_name(v.get("jobName", "")).replace("%", "%%")
    pat = v.get("sessionPattern") or DEFAULTS["sessionPattern"]
    pat = pat.replace("%", "%%")
    out = pat.replace("{date}", "%Y-%m-%d").replace("{time}", "%H%M%S").replace("{job}", job)
    out = re.sub(r"\s+", " ", re.sub(r"\s*-\s*-\s*", " - ", out)).strip(" -_")
    return _clean_name(out) or "Snap Session %Y-%m-%d %H%M%S"


def _apply(values: dict):
    config.MEMORY_PREFIX = values["memoryPrefix"]
    config.FILENAME_PREFIX = values["filePrefix"]
    config.LCD_REVIEW_HOLD_SEC = values["lcdHoldSec"]
    config.RATINGS_WRITE = values["ratingsWrite"]
    config.SHUTDOWN_RAW_DRAIN_MAX_SEC = 60.0 if values["copyRawsOnQuit"] else 0.0
    logging.getLogger().setLevel(getattr(logging, values["logLevel"], logging.INFO))
    try:
        import wireless
        wireless.TG_POLL_SEC = values["wlPollSec"]
        wireless.RECONNECT_SEC = values["wlRetrySec"]
    except Exception:  # noqa: BLE001
        pass
    dest = _state["destination"]
    if dest is not None:
        dest.set_base(Path(values["sessionBase"]), session_format(values))


def load_and_apply(destination):
    """At startup, before the first session folder is used."""
    _state["destination"] = destination
    saved = {}
    try:
        saved = json.loads(PATH.read_text())
    except (OSError, ValueError):
        pass
    _state["values"] = _validate(saved) if saved else dict(DEFAULTS)
    _apply(_state["values"])
    changed = [k for k in DEFAULTS if _state["values"][k] != DEFAULTS[k]]
    if changed:
        log.info("settings: %s", ", ".join(changed))


def _save():
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_state["values"], indent=1))
        os.replace(tmp, PATH)
    except OSError as e:
        log.warning("couldn't save settings (%s)", type(e).__name__)


def handle(cmd: dict, emit) -> bool:
    t = cmd.get("type")
    if t == "settings_get":
        pass
    elif t == "settings_set":
        new = _validate(cmd.get("settings") or {})
        base_changed = new["sessionBase"] != _state["values"]["sessionBase"]
        if base_changed:
            try:
                Path(new["sessionBase"]).mkdir(parents=True, exist_ok=True)
            except OSError:
                emit({"type": "notice", "message": "That folder can't be used for sessions (it can't be created or written)."})
                new["sessionBase"] = _state["values"]["sessionBase"]
        _state["values"] = new
        _apply(new)
        _save()
        log.info("settings changed: %s", ", ".join(sorted((cmd.get("settings") or {}).keys())))
    elif t == "settings_reset":
        _state["values"] = dict(DEFAULTS)
        _apply(_state["values"])
        _save()
    else:
        return False
    emit({"type": "settings", "settings": dict(_state["values"]), "defaults": dict(DEFAULTS),
          "sessionExample": __import__("datetime").datetime.now().strftime(session_format())})
    return True
