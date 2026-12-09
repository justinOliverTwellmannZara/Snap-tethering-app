"""
Handles everything about getting bytes from the camera safely onto disk,
and associating a RAW + JPEG pair into a single logical "Capture".

Data-integrity rules enforced here (per spec):
  - Never consider a file "saved" until it has fully landed on disk.
  - Write to a temp filename, then atomically rename to the final name.
  - Never silently overwrite an existing file.
  - Never alter/rename the original camera filename unless explicitly configured.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
import uuid
import itertools
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Dict

import config

log = logging.getLogger(__name__)


@dataclass
class Capture:
    """One logical photograph, which may be backed by a JPEG, a RAW, or both.

    RAW+JPEG association is keyed on the camera's base filename (the part
    before the extension) since Nikon bodies shooting RAW+JPEG give both
    files the same base name (e.g. DSC_0001.JPG / DSC_0001.NEF). This is
    more reliable than timing alone, since the two files can arrive at
    different times (JPEG first, RAW streaming in afterward).
    """
    capture_id: str
    base_name: str
    captured_at: float
    jpeg_path: Optional[Path] = None
    raw_path: Optional[Path] = None
    jpeg_pending: bool = False
    raw_pending: bool = False
    rating: int = 0  # 0 = unrated, 1-4 stars otherwise
    # Folder this capture's files are saved in. Set when its first file lands
    # and reused for the partner file, so a RAW that is still being copied off
    # the card after "Start new session" goes next to its own JPEG in the OLD
    # session folder rather than into the new one.
    dest_dir: Optional[Path] = None
    # RAW-only shots (4.8): jpeg_path points at the camera's own JPEG taken out of
    # the NEF (kept in the cache folder, not the session folder).
    preview_from_raw: bool = False
    # (folder, name) of this shot's RAW on the camera's card, when there is one
    # (4.9.4: COPY RATED RAWS copies it later, in any SAVE TO mode)
    card_raw: Optional[tuple] = None

    @property
    def is_complete(self) -> bool:
        """True once every file we expect for this capture has landed."""
        jpeg_ok = self.jpeg_path is not None or not self.jpeg_pending
        raw_ok = self.raw_path is not None or not self.raw_pending
        return jpeg_ok and raw_ok

    def to_dict(self) -> dict:
        return {
            "captureId": self.capture_id,
            "baseName": self.base_name,
            "capturedAt": self.captured_at,
            "hasJpeg": self.jpeg_path is not None,
            "previewFromRaw": self.preview_from_raw,
            "hasRaw": self.raw_path is not None,
            "jpegPending": self.jpeg_pending and self.jpeg_path is None,
            "rawPending": self.raw_pending and self.raw_path is None,
            "rawOnCard": self.card_raw is not None and self.raw_path is None,
            "rating": self.rating,
        }


class CaptureRegistry:
    """In-memory index of captures for this session, keyed by base filename.

    This is what prevents a RAW arriving after its JPEG from becoming a
    second gallery entry: the second file just fills in the existing
    Capture object instead of creating a new one.

    Touched from the camera thread and the gallery thread pool, so every
    method takes the lock. reset() is "Start new session": the filmstrip
    empties, but Capture objects handed out earlier stay valid (a RAW still
    queued on the card keeps a reference to its own Capture and is saved
    into that capture's folder -- see CameraWorker._pending_raw_owner).
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._by_base_name: Dict[str, Capture] = {}
        self._by_id: Dict[str, Capture] = {}
        self._order: list[str] = []  # base_name insertion order, for gallery display

    def get_or_create(self, base_name: str) -> Capture:
        with self._lock:
            cap = self._by_base_name.get(base_name)
            if cap is None:
                cap = Capture(
                    capture_id=str(uuid.uuid4()),
                    base_name=base_name,
                    captured_at=time.time(),
                )
                self._by_base_name[base_name] = cap
                self._by_id[cap.capture_id] = cap
                self._order.append(base_name)
            return cap

    def find(self, base_name: str) -> Optional[Capture]:
        with self._lock:
            return self._by_base_name.get(base_name)

    def all_captures_newest_first(self) -> list[Capture]:
        with self._lock:
            return [self._by_base_name[b] for b in reversed(self._order)]

    def get_by_id(self, capture_id: str) -> Optional[Capture]:
        with self._lock:
            return self._by_id.get(capture_id)

    def contains(self, capture: Capture) -> bool:
        with self._lock:
            return self._by_id.get(capture.capture_id) is capture

    def latest(self) -> Optional[Capture]:
        with self._lock:
            if not self._order:
                return None
            return self._by_base_name[self._order[-1]]

    def reset(self) -> list[Capture]:
        """Forget every capture (new session). Returns what was removed."""
        with self._lock:
            removed = list(self._by_base_name.values())
            self._by_base_name = {}
            self._by_id = {}
            self._order = []
            return removed


def _split_base_and_ext(camera_filename: str) -> tuple[str, str]:
    stem = Path(camera_filename).stem
    ext = Path(camera_filename).suffix.lower()
    return stem, ext


def resolve_destination_path(dest_dir: Path, desired_filename: str) -> Path:
    """Return a safe final path for desired_filename inside dest_dir.

    Never overwrites an existing file: if desired_filename is taken, append
    a numeric suffix before the extension, incrementing until free. This is
    only reached on genuine collisions (e.g. two sessions reusing camera
    filenames) since PRESERVE_ORIGINAL_FILENAME keeps names as-is otherwise.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / desired_filename
    if not candidate.exists():
        return candidate

    stem, ext = _split_base_and_ext(desired_filename)
    for n in itertools.count(1):
        candidate = dest_dir / f"{stem}_{n}{ext}"
        if not candidate.exists():
            return candidate


def save_bytes_safely(data: bytes, dest_dir: Path, camera_filename: str) -> Path:
    """Write `data` to dest_dir/camera_filename without ever exposing a
    partially-written file at the final name.

    Writes to a `.part`-suffixed temp file first, flushes+fsyncs, then
    os.replace()'s it into place. os.replace is atomic on the same
    filesystem, so a crash mid-write can never leave a half-written file
    sitting at the real filename.
    """
    prefix = getattr(config, "FILENAME_PREFIX", "") or ""
    if prefix and prefix[-1] not in "_- .":
        prefix += "_"                                     # JOB -> JOB_DSC_0001.NEF
    if prefix and not camera_filename.startswith(prefix) and not camera_filename.startswith("TL_"):
        camera_filename = prefix + camera_filename      # Settings > General (timelapse frames excepted)
    final_path = resolve_destination_path(dest_dir, camera_filename)
    temp_path = final_path.with_name(final_path.name + f".{uuid.uuid4().hex[:8]}.part")

    with open(temp_path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

    os.replace(temp_path, final_path)  # atomic rename
    return final_path


def cleanup_orphaned_temp_files(dest_dir: Path) -> list[str]:
    """On startup, find any leftover .part files from a previous crash.

    Per the spec's recovery requirements: preserve completed files, and
    either preserve or safely remove partials — never silently pretend
    they're valid. We leave them in place but report them so the UI/
    diagnostics can surface "incomplete transfer detected" rather than
    silently deleting potential evidence of what went wrong.
    """
    if not dest_dir.exists():
        return []
    return [p.name for p in dest_dir.glob("*.part")]


_XMP_TEMPLATE = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/">
   <xmp:Rating>{rating}</xmp:Rating>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""


_exiftool_checked = False
_exiftool_bin: Optional[str] = None


# Common install locations to fall back to if a plain PATH lookup comes up
# empty. This matters because an app launched from Finder/Dock/a login item
# does NOT inherit the PATH a Terminal shell builds from .zshrc/.bash_profile
# -- so `which exiftool` succeeding in Terminal doesn't guarantee the running
# app can find it the same way. Covers the standard installer location
# (/usr/local/bin, used by the official exiftool .pkg installer and by
# Homebrew on Intel Macs) and Homebrew's Apple Silicon prefix.
_EXIFTOOL_FALLBACK_PATHS = (
    "/usr/local/bin/exiftool",
    "/opt/homebrew/bin/exiftool",
)


def _find_exiftool() -> Optional[str]:
    """Locate the exiftool binary once per process.

    exiftool is an external dependency (not bundled) -- installed either
    via the official Camera Bits/Phil Harvey installer package (lands in
    /usr/local/bin) or via `brew install exiftool`. We cache the lookup
    (including a negative result) so a missing install only logs once
    instead of once per shot.
    """
    global _exiftool_checked, _exiftool_bin
    if _exiftool_checked:
        return _exiftool_bin
    _exiftool_checked = True
    override = getattr(config, "EXIFTOOL_PATH", None)
    if override and Path(override).exists():
        _exiftool_bin = override
    else:
        _exiftool_bin = shutil.which("exiftool")
        if not _exiftool_bin:
            for candidate in _EXIFTOOL_FALLBACK_PATHS:
                if Path(candidate).exists():
                    _exiftool_bin = candidate
                    break
    if not _exiftool_bin:
        log.warning(
            "exiftool not found on PATH -- star ratings will only be written to .xmp "
            "sidecars, which Photo Mechanic does not read for RAW files (it checks "
            "embedded metadata first and never falls back to the sidecar). Install it "
            "with `brew install exiftool` to have ratings show up in Photo Mechanic too."
        )
    else:
        log.info("Embedding ratings into RAW files via exiftool at %s", _exiftool_bin)
    return _exiftool_bin


def _embed_rating_in_raw(raw_path: Path, rating: int) -> None:
    """Write the star rating directly into the RAW file's own embedded
    XMP metadata, via exiftool.

    This exists specifically for Photo Mechanic: it reads a RAW's
    embedded metadata in preference to any .xmp sidecar sitting next to
    it, and (per Camera Bits' own forum) has no setting to change that
    ordering. Lightroom/Bridge/ACR read the sidecar directly, which is
    why the sidecar alone was already showing ratings there.

    exiftool writes metadata only -- it does not touch pixel data -- and
    does its own temp-file-plus-rename under the hood, so this is safe
    to call with -overwrite_original (no stray "_original" backups
    piling up in the capture folder).  If exiftool isn't installed this
    silently no-ops (after one logged warning) rather than blocking the
    rest of the rating write.
    """
    if not getattr(config, "EXIFTOOL_ENABLED", True):
        return
    exe = _find_exiftool()
    if not exe or not raw_path.exists():
        return

    rating_arg = f"-XMP-xmp:Rating={rating}" if rating > 0 else "-XMP-xmp:Rating="
    try:
        result = subprocess.run(
            [exe, "-overwrite_original", "-q", "-q", rating_arg, str(raw_path)],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode != 0:
            log.warning("exiftool failed to embed rating in %s: %s",
                        raw_path.name, result.stderr.strip() or result.stdout.strip())
    except (subprocess.TimeoutExpired, OSError) as e:
        log.warning("exiftool call failed for %s: %s", raw_path.name, e)


def write_rating_xmp(raw_path: Path, rating: int) -> None:
    """Write (or clear) a standard XMP sidecar next to the RAW file,
    recognized by Lightroom/Bridge/Capture One as the star rating, and
    also embed the same rating directly into the RAW file itself via
    exiftool, which Photo Mechanic requires (see _embed_rating_in_raw).
    Deliberately attached to the RAW file, not the JPEG -- per the
    photographer's workflow, the RAW is what gets opened later.

    rating 0 (unrated/cleared) deletes the sidecar entirely rather than
    writing an empty/zero rating, so a cleared rating doesn't leave a
    stray file behind. Uses the same atomic write pattern as image
    saves (temp file + os.replace) so a crash mid-write can't leave a
    corrupt sidecar.
    """
    sidecar_path = raw_path.with_suffix(".xmp")
    where = getattr(config, "RATINGS_WRITE", "both")     # Settings > General: both | sidecar | embedded
    if rating <= 0:
        try:
            sidecar_path.unlink()
        except FileNotFoundError:
            pass
        if where != "sidecar":
            _embed_rating_in_raw(raw_path, 0)
        return
    if where == "embedded":
        try:
            sidecar_path.unlink()          # a sidecar from before would contradict the file
        except FileNotFoundError:
            pass
        _embed_rating_in_raw(raw_path, rating)
        return

    content = _XMP_TEMPLATE.format(rating=rating).encode("utf-8")
    temp_path = sidecar_path.with_name(sidecar_path.name + f".{uuid.uuid4().hex[:8]}.part")
    with open(temp_path, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp_path, sidecar_path)

    if where != "sidecar":
        _embed_rating_in_raw(raw_path, rating)
