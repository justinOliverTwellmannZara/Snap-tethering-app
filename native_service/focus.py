"""
Where did the camera focus? -- data for the focus checker.

Nikon bodies record the autofocus result in the JPEG's (and NEF's) maker
notes. This module asks exiftool for those tags and turns them into a box on
the photo, in 0..1 coordinates of the image AS DISPLAYED (i.e. after the EXIF
rotation is applied), which is what the browser draws on.

Two kinds of AF data exist:
  * Viewfinder (phase-detect) AF, e.g. the D810's 51-point module: the camera
    only records point NAMES ("C6", "B5,C5,C6"...). Their positions on the
    frame come from nikon_af_maps.json (see packaging/tools/make_af_maps.py).
  * Live-view (contrast-detect) AF: the camera records the exact AF box
    (AFAreaXPosition/YPosition/Width/Height in AFImageWidth x AFImageHeight).

Everything here only READS files. Nothing is ever written to a photo.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Optional

import file_manager

log = logging.getLogger("focus")

_MAPS_PATH = Path(__file__).with_name("nikon_af_maps.json")
try:
    _MAPS = json.loads(_MAPS_PATH.read_text())
except (OSError, ValueError) as e:  # never fatal -- contrast-AF shots still work
    log.warning("AF point maps not loaded (%s) -- viewfinder AF points can't be placed", e)
    _MAPS = {"models": {}, "aliases": {}}

_TAGS = [
    "Model", "AFAreaMode", "FocusMode", "PrimaryAFPoint", "AFPointsUsed", "AFPointsInFocus",
    "AFPointsSelected", "AFAreaXPosition", "AFAreaYPosition", "AFAreaWidth", "AFAreaHeight",
    "AFImageWidth", "AFImageHeight", "ContrastDetectAF", "PhaseDetectAF", "CropHiSpeed",
    "Orientation#", "ImageWidth", "ImageHeight",
]

_POINT_RE = re.compile(r"\b([A-Z])(\d{1,2})\b")


def read_af_metadata(path: Path) -> dict:
    """Run exiftool on one file and return the AF-related tags (strings/numbers).
    Raises RuntimeError with a readable reason if exiftool isn't usable."""
    exe = file_manager._find_exiftool()
    if not exe:
        raise RuntimeError("exiftool is not available, so the focus point can't be read")
    cmd = [exe, "-j", "-q", "-q"] + ["-" + t for t in _TAGS] + [str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"exiftool failed: {e}") from e
    try:
        data = json.loads(out.stdout or "[]")
    except ValueError as e:
        raise RuntimeError(f"exiftool returned unreadable output: {out.stderr.strip() or e}") from e
    return data[0] if data else {}


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _points_in(value) -> list[str]:
    if not value or not isinstance(value, str) or "(none)" in value.lower():
        return []
    seen = []
    for letter, number in _POINT_RE.findall(value.upper()):
        name = f"{letter}{int(number)}"
        if name not in seen:
            seen.append(name)
    return seen


def _model_map(model: str) -> Optional[dict]:
    key = (model or "").strip().lower()
    if not key.startswith("nikon"):
        key = "nikon " + key
    key = _MAPS.get("aliases", {}).get(key, key)
    return _MAPS.get("models", {}).get(key)


def _crop(meta: dict):
    """CropHiSpeed, e.g. '1.2x Crop (7424x4924 cropped to 6144x4080 at pixel 640,420)'.
    Returns (native_w, native_h, cropped_w, cropped_h) or None when uncropped."""
    text = str(meta.get("CropHiSpeed") or "")
    m = re.search(r"\((\d+)x(\d+) cropped to (\d+)x(\d+)", text)
    if not m or text.lower().startswith("off") or "uncropped" in text.lower():
        return None
    nw, nh, cw, ch = (int(g) for g in m.groups())
    if (nw, nh) == (cw, ch):
        return None
    return nw, nh, cw, ch


def _orient(box: dict, orientation: int) -> dict:
    """Map a box from sensor coordinates to displayed coordinates (EXIF rotation)."""
    x, y, w, h = box["x"], box["y"], box["w"], box["h"]
    if orientation in (6, 5):      # displayed = sensor rotated 90 deg clockwise
        return {"x": 1 - y, "y": x, "w": h, "h": w}
    if orientation in (8, 7):      # rotated 90 deg counter-clockwise
        return {"x": y, "y": 1 - x, "w": h, "h": w}
    if orientation in (3, 4):      # upside down
        return {"x": 1 - x, "y": 1 - y, "w": w, "h": h}
    return dict(box)


def _clamp_box(b: dict) -> dict:
    return {k: round(min(1.0, max(0.0, float(v))), 5) for k, v in b.items()}


def compute_focus(meta: dict) -> dict:
    """Turn exiftool tags into {"found": bool, "primary": box, "others": [box...],
    "label": str, "reason": str}. Boxes are {x, y, w, h}: CENTER x/y and size, all
    as fractions of the displayed image."""
    orientation = int(_num(meta.get("Orientation")) or 1)
    mode = str(meta.get("AFAreaMode") or "").strip()
    focus_mode = str(meta.get("FocusMode") or "").strip()
    model = str(meta.get("Model") or "").strip()

    # 1) Live view / contrast-detect: the exact box is recorded.
    cx, cy = _num(meta.get("AFAreaXPosition")), _num(meta.get("AFAreaYPosition"))
    aw, ah = _num(meta.get("AFAreaWidth")), _num(meta.get("AFAreaHeight"))
    iw, ih = _num(meta.get("AFImageWidth")), _num(meta.get("AFImageHeight"))
    contrast = str(meta.get("ContrastDetectAF") or "").lower()
    if (cx and cy and aw and ah and iw and ih and not contrast.startswith("off")):
        box = {"x": cx / iw, "y": cy / ih, "w": aw / iw, "h": ah / ih}
        return {
            "found": True,
            "primary": _clamp_box(_orient(box, orientation)),
            "others": [],
            "label": "Live view AF" + (f" · {mode}" if mode else ""),
            "reason": "",
        }

    # 2) Viewfinder (phase-detect): named points, placed with the model's map.
    primary_names = _points_in(meta.get("PrimaryAFPoint"))
    used = _points_in(meta.get("AFPointsUsed")) or _points_in(meta.get("AFPointsInFocus")) \
        or _points_in(meta.get("AFPointsSelected"))
    if not primary_names and not used:
        why = "No focus point was recorded for this shot"
        if focus_mode.upper().startswith("M"):
            why += " (manual focus)"
        return {"found": False, "primary": None, "others": [], "label": mode, "reason": why + "."}

    amap = _model_map(model)
    if amap is None:
        return {"found": False, "primary": None, "others": [],
                "label": ", ".join(primary_names or used),
                "reason": f"This app doesn't have the AF point layout for the {model or 'camera'} yet."}

    mw, mh = float(amap["width"]), float(amap["height"])
    crop = _crop(meta)
    off_x = off_y = 0.0
    span_w, span_h = mw, mh
    if crop:
        nw, nh, cw, ch = crop
        off_x, off_y = (nw - cw) / 2.0, (nh - ch) / 2.0
        span_w, span_h = mw - (nw - cw), mh - (nh - ch)

    def box_for(name: str) -> Optional[dict]:
        p = amap["points"].get(name)
        if not p:
            return None
        x, y, w, h = p
        b = {"x": (x - off_x) / span_w, "y": (y - off_y) / span_h, "w": w / span_w, "h": h / span_h}
        return _clamp_box(_orient(b, orientation))

    others = [b for b in (box_for(n) for n in used if n not in primary_names) if b]
    primary = next((b for b in (box_for(n) for n in primary_names) if b), None)
    if primary is None and others:
        # Auto-area without a primary point: center on the middle of the used points.
        xs0 = [o["x"] - o["w"] / 2 for o in others]
        xs1 = [o["x"] + o["w"] / 2 for o in others]
        ys0 = [o["y"] - o["h"] / 2 for o in others]
        ys1 = [o["y"] + o["h"] / 2 for o in others]
        primary = _clamp_box({"x": (min(xs0) + max(xs1)) / 2, "y": (min(ys0) + max(ys1)) / 2,
                              "w": max(xs1) - min(xs0), "h": max(ys1) - min(ys0)})
    if primary is None:
        return {"found": False, "primary": None, "others": [], "label": ", ".join(primary_names or used),
                "reason": "The recorded AF point isn't in this camera's AF map."}

    names = primary_names or used
    label = names[0] if len(names) == 1 else f"{len(used) or len(names)} points"
    if mode:
        label += f" · {mode}"
    return {"found": True, "primary": primary, "others": others, "label": label, "reason": ""}


def focus_for_file(path: Path) -> dict:
    try:
        meta = read_af_metadata(path)
    except RuntimeError as e:
        return {"found": False, "primary": None, "others": [], "label": "", "reason": str(e) + "."}
    result = compute_focus(meta)
    log.info("focus: %s -> %s", Path(path).name,
             result["label"] if result["found"] else result["reason"])
    return result
