"""
A timelapse session on disk.

    <destination>/Timelapse 2026-09-28 1805/
        TL_000001.JPG  TL_000001.NEF  TL_000002.JPG ...      <- the frames
        .tetherlapse/
            session.json     schedule, state, counters (rewritten atomically)
            frames.jsonl     one line per frame, appended as it arrives
            thumbs/000001.jpg ...                            (320 px)
            session.log      what happened, in plain words

Everything needed to pick a session up again after a crash, a quit or a
restart is in that folder, so a session can also be moved to another drive.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path

import tl_config as config
import orientation
from tl_names import scrub

log = logging.getLogger("session")

META = ".tetherlapse"
FRAME_RE = re.compile(r"^%s_(\d{6})\.(jpe?g|nef|nrw)$" % re.escape(config.FRAME_PREFIX), re.I)


def _atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{uuid.uuid4().hex[:6]}.part")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Session:
    def __init__(self, folder: Path, name: str, schedule: dict, sid: str | None = None):
        self.folder = Path(folder)
        self.name = name
        self.sid = sid or uuid.uuid4().hex[:12]
        self.schedule = schedule
        self.created = time.time()
        self.state = "new"
        self.started_at: float | None = None     # first frame fired
        self.ended_at: float | None = None
        self.clean_exit = True
        self.missed = 0          # fired, never arrived
        self.skipped_slots = 0   # interval slots that passed without a frame (camera busy/away)
        self.failed = 0          # the camera refused the shutter command
        self.frames: list[dict] = []
        self._by_n: dict[int, dict] = {}
        self._by_base: dict[str, int] = {}
        self._lock = threading.RLock()
        self.next_n = 1
        # imported folders (photos shot by the camera on its own): TetherLapse's
        # own files live in Application Support, never in the photo folder
        self.imported = False
        self.meta_dir: Path | None = None
        self.export_dir: Path | None = None
        self.import_info: dict = {}

    # ---------------------------------------------------------------- paths
    @property
    def meta(self) -> Path:
        return self.meta_dir or (self.folder / META)

    @property
    def exports_dir(self) -> Path:
        return self.export_dir or (self.folder / "Exports")

    def thumb_path(self, n: int) -> Path:
        return self.meta / "thumbs" / f"{n:06d}.jpg"

    # ---------------------------------------------------------------- persistence
    def to_json(self) -> dict:
        return {
            "app": config.APP_NAME, "appVersion": config.APP_VERSION, "sid": self.sid, "name": self.name,
            "created": self.created, "state": self.state, "startedAt": self.started_at, "endedAt": self.ended_at,
            "cleanExit": self.clean_exit, "schedule": self.schedule, "missed": self.missed,
            "skippedSlots": self.skipped_slots, "failed": self.failed, "frameCount": len(self.frames),
            "nextN": self.next_n, "imported": self.imported, "folder": str(self.folder),
            "importInfo": self.import_info,
        }

    def save(self):
        with self._lock:
            try:
                _atomic_write(self.meta / "session.json", json.dumps(self.to_json(), indent=1))
            except OSError as e:
                log.error("couldn't save session state (%s)", e)

    def log_line(self, text: str):
        try:
            self.meta.mkdir(parents=True, exist_ok=True)
            with open(self.meta / "session.log", "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + scrub(text) + "\n")
        except OSError:
            pass

    def _append(self, rec: dict):
        try:
            self.meta.mkdir(parents=True, exist_ok=True)
            with open(self.meta / "frames.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            log.error("couldn't write the frame list (%s)", e)

    @classmethod
    def load(cls, folder: Path) -> "Session":
        folder = Path(folder)
        data = json.loads((folder / META / "session.json").read_text(encoding="utf-8"))
        s = cls(folder, data.get("name") or folder.name, data.get("schedule") or {}, sid=data.get("sid"))
        s.created = data.get("created") or time.time()
        s.state = data.get("state") or "stopped"
        s.started_at = data.get("startedAt")
        s.ended_at = data.get("endedAt")
        s.clean_exit = bool(data.get("cleanExit", True))
        s.missed = int(data.get("missed") or 0)
        s.skipped_slots = int(data.get("skippedSlots") or 0)
        s.failed = int(data.get("failed") or 0)
        fl = folder / META / "frames.jsonl"
        if fl.exists():
            for line in fl.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # a line cut short by a crash
                n = rec.get("n")
                if not isinstance(n, int):
                    continue
                if n in s._by_n:
                    s._by_n[n].update(rec)
                else:
                    s._by_n[n] = rec
                    s.frames.append(rec)
        s._reconcile_with_disk()
        s.frames.sort(key=lambda r: r["n"])
        for r in s.frames:
            if r.get("base"):
                s._by_base[r["base"]] = r["n"]
        s.next_n = max([r["n"] for r in s.frames] + [int(data.get("nextN") or 1) - 1, 0]) + 1
        return s

    def _reconcile_with_disk(self):
        """Frames saved to disk whose line never made it into frames.jsonl
        (e.g. the app stopped between the two) are added back."""
        try:
            names = os.listdir(self.folder)
        except OSError:
            return
        found: dict[int, dict] = {}
        for nm in names:
            m = FRAME_RE.match(nm)
            if not m:
                continue
            n = int(m.group(1))
            rec = found.setdefault(n, {"n": n, "base": f"{config.FRAME_PREFIX}_{n:06d}"})
            if m.group(2).lower().startswith("jp"):
                rec["jpeg"] = nm
            else:
                rec["raw"] = nm
        for n, rec in found.items():
            if n in self._by_n:
                have = self._by_n[n]
                for k in ("jpeg", "raw"):
                    if rec.get(k) and not have.get(k):
                        have[k] = rec[k]
                continue
            try:
                rec["t"] = os.path.getmtime(self.folder / (rec.get("jpeg") or rec.get("raw")))
            except OSError:
                rec["t"] = 0
            rec["recovered"] = True
            self._by_n[n] = rec
            self.frames.append(rec)

    # ---------------------------------------------------------------- frames
    def allocate_base(self) -> str:
        """Name for the next frame coming from the camera's memory."""
        with self._lock:
            n = self.next_n
            while (self.folder / f"{config.FRAME_PREFIX}_{n:06d}.JPG").exists() or \
                    (self.folder / f"{config.FRAME_PREFIX}_{n:06d}.NEF").exists():
                n += 1
            self.next_n = n + 1
            base = f"{config.FRAME_PREFIX}_{n:06d}"
            self._by_base[base] = n
            return base

    def frame_for_base(self, base: str, create: bool = True) -> dict | None:
        with self._lock:
            n = self._by_base.get(base)
            if n is not None and n in self._by_n:
                return self._by_n[n]
            if not create:
                return None
            if n is None:  # a camera file name (card fallback): next number in line
                n = self.next_n
                self.next_n += 1
                self._by_base[base] = n
            rec = {"n": n, "base": base}
            self._by_n[n] = rec
            self.frames.append(rec)
            return rec

    def owns_base(self, base: str) -> bool:
        """This name was given out by allocate_base (a frame of this timelapse)."""
        with self._lock:
            return base in self._by_base

    def update_frame(self, rec: dict, **fields):
        with self._lock:
            rec.update(fields)
            self._append({"n": rec["n"], **fields} if "base" not in fields and rec.get("_written")
                         else {**{k: v for k, v in rec.items() if not k.startswith("_")}})
            rec["_written"] = True

    def frame(self, n: int) -> dict | None:
        return self._by_n.get(n)

    def public_frames(self) -> list[dict]:
        with self._lock:
            return [public_frame(r) for r in self.frames if r.get("jpeg") or r.get("raw")]

    def jpeg_path(self, n: int) -> Path | None:
        r = self._by_n.get(n)
        if not r:
            return None
        if r.get("jpeg"):
            return self.folder / r["jpeg"]
        return None

    def ensure_thumb(self, n: int) -> Path | None:
        """The 320 px thumbnail, made from the frame's JPEG if it isn't there yet."""
        p = self.thumb_path(n)
        if p.exists():
            return p
        src = self.jpeg_path(n)
        data = None
        if src is not None and src.exists():
            data = src.read_bytes()
        else:
            r = self._by_n.get(n) or {}
            if r.get("raw") and (self.folder / r["raw"]).exists():
                import raw_preview
                data = raw_preview.preview_jpeg_from_file(self.folder / r["raw"])
        if not data:
            return None
        try:
            thumb = orientation.render_oriented_preview_jpeg(data, max_dimension=320, quality=78)
        except orientation.OrientationError:
            return None
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_bytes(p, thumb)
        except OSError:
            return None
        return p

    def play_path(self, n: int) -> Path:
        return self.meta / "play" / f"{n:06d}.jpg"

    def ensure_play(self, n: int) -> Path | None:
        """~900 px frame for the preview player (made once, kept in .tetherlapse/play)."""
        p = self.play_path(n)
        if p.exists():
            return p
        src = self.jpeg_path(n)
        data = None
        if src is not None and src.exists():
            data = src.read_bytes()
        else:
            r = self._by_n.get(n) or {}
            if r.get("raw") and (self.folder / r["raw"]).exists():
                import raw_preview
                data = raw_preview.preview_jpeg_from_file(self.folder / r["raw"])
        if not data:
            return None
        try:
            img = orientation.render_oriented_preview_jpeg(data, max_dimension=900, quality=80)
            _atomic_write_bytes(p, img)
        except (orientation.OrientationError, OSError):
            return None
        return p

    # ---------------------------------------------------------------- imported folders
    @staticmethod
    def import_meta_dir(folder: Path) -> Path:
        import hashlib
        key = hashlib.sha1(str(Path(folder).resolve()).encode("utf-8")).hexdigest()[:16]
        return config.SUPPORT_DIR / "imports" / key

    @classmethod
    def import_folder(cls, folder: Path, progress=None) -> "Session":
        """A folder of photos the camera shot by itself (its interval timer),
        e.g. copied off the card -- or the card's DCIM folder itself. Photos in
        sub-folders count too (a long timelapse fills 100ND810, 101ND810...).
        Frames are put in the order they were TAKEN (the time in each photo),
        so a file counter rolling over from 9999 to 0001 doesn't matter.
        Nothing is written into the photo folder."""
        folder = Path(folder)
        meta = cls.import_meta_dir(folder)
        files = _scan_photos(folder)
        signature = f"{len(files)}:{max((m for _, _, m in files), default=0):.0f}"
        cached = meta / "session.json"
        if cached.exists():
            try:
                data = json.loads(cached.read_text(encoding="utf-8"))
                if data.get("importInfo", {}).get("signature") == signature:
                    s = cls._load_from(folder, meta)
                    s.imported = True
                    return s
            except Exception:
                pass
        pairs: dict[str, dict] = {}
        for rel, kind, mtime in files:
            stem = os.path.splitext(rel)[0]
            rec = pairs.setdefault(stem, {"base": stem})
            rec["jpeg" if kind == "jpeg" else "raw"] = rel
            rec.setdefault("mtime", mtime)
        recs = list(pairs.values())
        for i, rec in enumerate(recs):
            t = None
            if rec.get("jpeg"):
                t = _exif_time(folder / rec["jpeg"])
            rec["t"] = t if t is not None else rec.pop("mtime", None)
            rec.pop("mtime", None)
            if progress and i % 50 == 0:
                progress(i, len(recs))
        recs.sort(key=lambda r: ((r.get("t") or 0), r["base"]))
        s = cls(folder, folder.name, {}, sid=None)
        s.state = "imported"
        s.imported = True
        s.meta_dir = meta
        for i, rec in enumerate(recs, start=1):
            rec["n"] = i
            s._by_n[i] = rec
            s._by_base[rec["base"]] = i
            s.frames.append(rec)
        s.next_n = len(s.frames) + 1
        times = [r["t"] for r in s.frames if r.get("t")]
        gaps = sorted(b - a for a, b in zip(times, times[1:]) if b - a > 0)
        s.import_info = {
            "signature": signature,
            "interval": gaps[len(gaps) // 2] if gaps else None,
            "span": (times[-1] - times[0]) if len(times) > 1 else None,
            "first": times[0] if times else None,
            "last": times[-1] if times else None,
            "jpegs": sum(1 for r in s.frames if r.get("jpeg")),
            "raws": sum(1 for r in s.frames if r.get("raw")),
            "subfolders": len({os.path.dirname(r["base"]) for r in s.frames}),
        }
        if s.frames:
            s.save()
            try:
                meta.mkdir(parents=True, exist_ok=True)
                with open(meta / "frames.jsonl", "w", encoding="utf-8") as f:
                    for r in s.frames:
                        f.write(json.dumps(r, separators=(",", ":")) + "\n")
            except OSError:
                pass
        return s

    @classmethod
    def _load_from(cls, folder: Path, meta: Path) -> "Session":
        data = json.loads((meta / "session.json").read_text(encoding="utf-8"))
        s = cls(folder, data.get("name") or folder.name, data.get("schedule") or {}, sid=data.get("sid"))
        s.meta_dir = meta
        s.created = data.get("created") or time.time()
        s.state = data.get("state") or "imported"
        s.import_info = data.get("importInfo") or {}
        for line in (meta / "frames.jsonl").read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec.get("n"), int) and rec["n"] not in s._by_n:
                s._by_n[rec["n"]] = rec
                s._by_base[rec.get("base", "")] = rec["n"]
                s.frames.append(rec)
        s.frames.sort(key=lambda r: r["n"])
        s.next_n = len(s.frames) + 1
        return s

    def write_thumb(self, n: int, data: bytes):
        try:
            _atomic_write_bytes(self.thumb_path(n), data)
        except OSError as e:
            log.warning("thumbnail for frame %d not saved (%s)", n, e)


def _atomic_write_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def public_frame(r: dict) -> dict:
    return {"n": r["n"], "t": r.get("t"), "name": r.get("base"), "hasJpeg": bool(r.get("jpeg")),
            "hasRaw": bool(r.get("raw")), "exp": r.get("exp"), "recovered": bool(r.get("recovered"))}


def is_session_folder(folder: Path) -> bool:
    return (Path(folder) / META / "session.json").exists()


_PHOTO_EXT = {".jpg": "jpeg", ".jpeg": "jpeg", ".nef": "raw", ".nrw": "raw"}


def _scan_photos(folder: Path, depth: int = 3) -> list[tuple[str, str, float]]:
    """(relative path, 'jpeg'|'raw', mtime) of every photo, sub-folders included
    (not hidden ones, not TetherLapse's own Exports)."""
    out = []

    def walk(d: Path, rel: str, level: int):
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if e.name.startswith(".") or e.name.startswith("._"):
                continue
            if e.is_dir(follow_symlinks=False):
                if level < depth and e.name != "Exports":
                    walk(Path(e.path), f"{rel}{e.name}/", level + 1)
                continue
            kind = _PHOTO_EXT.get(os.path.splitext(e.name)[1].lower())
            if kind:
                try:
                    out.append((rel + e.name, kind, e.stat().st_mtime))
                except OSError:
                    pass
    walk(Path(folder), "", 0)
    return out


def _exif_time(path: Path) -> float | None:
    """When the photo was taken (DateTimeOriginal + sub-seconds), as a timestamp."""
    import datetime as _dt
    from PIL import Image
    try:
        with Image.open(path) as im:
            ex = im.getexif()
            sub = ex.get_ifd(0x8769) if hasattr(ex, "get_ifd") else {}
            dto = sub.get(0x9003) or ex.get(0x0132)
            if not dto:
                return None
            t = _dt.datetime.strptime(str(dto).strip()[:19], "%Y:%m:%d %H:%M:%S").timestamp()
            ss = str(sub.get(0x9291) or "").strip()
            if ss.isdigit():
                t += int(ss) / (10 ** len(ss))
            return t
    except Exception:
        return None
