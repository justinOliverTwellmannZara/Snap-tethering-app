"""
RAW view: turn a copied .NEF into a JPEG the app can show.

On a Mac the RAW is really decoded, with macOS's own RAW engine (the one
Preview and Photos use), through the built-in `sips` tool. That is slow --
a few seconds per shot on a D810 file -- but it shows the RAW data itself,
not the camera's JPEG. The result is kept in a cache folder, so each shot is
only decoded once.

If that isn't possible (not a Mac, or macOS doesn't know the camera), the
full-size preview the camera embeds in the NEF is extracted with exiftool
instead, and the result says so.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import file_manager

log = logging.getLogger("raw_render")

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_sources: dict[str, str] = {}   # capture_id -> "macOS RAW decode" / "embedded preview"


def cache_dir() -> Path:
    if sys.platform == "darwin":
        d = Path.home() / "Library" / "Caches" / "CameraTether" / "raw-view"
    else:
        d = Path(tempfile.gettempdir()) / "cameratether-raw-view"
    d.mkdir(parents=True, exist_ok=True)
    return d


def clear_cache():
    """Called at start-up: renders are only for the current run."""
    try:
        shutil.rmtree(cache_dir(), ignore_errors=True)
    except OSError:
        pass


def _lock_for(capture_id: str) -> threading.Lock:
    with _locks_guard:
        lock = _locks.get(capture_id)
        if lock is None:
            lock = _locks[capture_id] = threading.Lock()
        return lock


def _decode_with_sips(raw_path: Path, out: Path) -> bool:
    sips = "/usr/bin/sips"
    if not os.path.exists(sips):
        return False
    tmp = out.with_suffix(".part.jpg")
    try:
        r = subprocess.run([sips, "-s", "format", "jpeg", "-s", "formatOptions", "92",
                            str(raw_path), "--out", str(tmp)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("RAW view: sips failed for %s: %s", raw_path.name, e)
        return False
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 10000:
        log.warning("RAW view: sips could not decode %s (%s)", raw_path.name,
                    (r.stderr or b"").decode("utf-8", "replace").strip()[:300])
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    os.replace(tmp, out)
    return True


def _extract_embedded(raw_path: Path, out: Path) -> bool:
    try:  # fast path: straight out of the NEF's TIFF structure (raw_preview)
        import raw_preview
        jpeg = raw_preview.preview_jpeg_from_file(raw_path)
        if jpeg:
            out.write_bytes(jpeg)
            return True
    except Exception:
        pass
    exiftool = file_manager._find_exiftool()
    if not exiftool:
        return False
    for tag in ("-JpgFromRaw", "-PreviewImage"):
        try:
            r = subprocess.run([exiftool, "-b", tag, str(raw_path)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if r.returncode == 0 and len(r.stdout) > 10000 and r.stdout[:2] == b"\xff\xd8":
            out.write_bytes(r.stdout)
            return True
    return False


def render(capture_id: str, raw_path) -> Path | None:
    """Full-size JPEG rendering of this shot's RAW, or None."""
    raw_path = Path(raw_path)
    out = cache_dir() / f"{capture_id}.jpg"
    with _lock_for(capture_id):
        if out.exists():
            return out
        if not raw_path.exists():
            return None
        import time
        t0 = time.time()
        if _decode_with_sips(raw_path, out):
            _sources[capture_id] = "macOS RAW decode"
        elif _extract_embedded(raw_path, out):
            _sources[capture_id] = "embedded preview"
        else:
            return None
        log.info("RAW view: %s rendered (%s) in %.1fs", raw_path.name, _sources[capture_id], time.time() - t0)
        return out


def source_of(capture_id: str) -> str:
    return _sources.get(capture_id, "")
