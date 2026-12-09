"""
Turning a session's frames into a video (or a clean image sequence).

Nothing here ever changes or deletes the frames: thinning ("keep every Nth
frame") and in/out points only decide which frames go into the export.

Video is made by the ffmpeg bundled inside the app (Resources/ffmpeg/ffmpeg,
passed in as TL_FFMPEG by run_service.sh). The kept frames are linked into a
temporary folder as 000001.jpg, 000002.jpg ... and read by ffmpeg in order.
"""
from __future__ import annotations

import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

import tl_config as config
import raw_preview

log = logging.getLogger("export")

FORMATS = {
    "prores422": {"label": "ProRes 422 (.mov)", "ext": ".mov"},
    "prores422hq": {"label": "ProRes 422 HQ (.mov)", "ext": ".mov"},
    "h264": {"label": "H.264 (.mp4)", "ext": ".mp4"},
    "h265": {"label": "H.265 / HEVC (.mp4)", "ext": ".mp4"},
    "jpegseq": {"label": "Numbered JPEG sequence (folder)", "ext": ""},
}
SIZES = {"full": None, "uhd": 3840, "hd": 1920}
H264_MAX_W = 4096


_FFMPEG_OK: dict = {}
FFMPEG_PROBLEM = ""


def find_ffmpeg() -> str | None:
    """The bundled ffmpeg (Snap.app/Contents/Resources/ffmpeg/ffmpeg), checked
    once that it actually runs on this Mac (it needs macOS 11 or newer)."""
    global FFMPEG_PROBLEM
    path = _find_ffmpeg_file()
    if path is None:
        FFMPEG_PROBLEM = "The video encoder (ffmpeg) wasn't found inside the app."
        return None
    if path not in _FFMPEG_OK:
        if sys.platform == "darwin":
            try:  # the app was downloaded: the encoder inside must not be blocked
                subprocess.run(["/usr/bin/xattr", "-d", "com.apple.quarantine", path],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            r = subprocess.run([path, "-hide_banner", "-version"], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=30)
            _FFMPEG_OK[path] = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            _FFMPEG_OK[path] = False
        if not _FFMPEG_OK[path]:
            log.warning("the bundled video encoder doesn't run on this Mac")
    if not _FFMPEG_OK[path]:
        FFMPEG_PROBLEM = ("The video encoder needs macOS 11 or newer, so videos can't be made on this Mac. "
                          "Export a numbered JPEG sequence here, or make the video on a newer Mac.")
        return None
    FFMPEG_PROBLEM = ""
    return path


def _find_ffmpeg_file() -> str | None:
    cands = [os.environ.get("TL_FFMPEG") or ""]
    here = Path(__file__).resolve().parent
    cands += [str(here.parent.parent / "ffmpeg" / "ffmpeg")]  # Resources/ffmpeg/ffmpeg in the app
    found = shutil.which("ffmpeg")
    if found:
        cands.append(found)
    cands += ["/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg", "/opt/local/bin/ffmpeg"]
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def kept_frames(frames: list[dict], every, first: int | None, last: int | None) -> list[dict]:
    """frames sorted by n; keep frames in [first, last], then every Nth starting at the first.
    `every` may be fractional (e.g. 3.4 -- frames picked evenly to hit an exact length)."""
    try:
        step = max(1.0, float(every or 1))
    except (TypeError, ValueError):
        step = 1.0
    sel = [f for f in frames if (first is None or f["n"] >= first) and (last is None or f["n"] <= last)]
    if abs(step - round(step)) < 1e-9:
        return sel[::int(round(step))]
    out, i = [], 0
    while True:
        k = int(math.floor(i * step + 1e-9))
        if k >= len(sel):
            return out
        out.append(sel[k])
        i += 1


def _round(x: float) -> int:
    return int(math.floor(x + 0.5))  # (matches the window's Math.round)


def _even(x: float) -> int:
    return max(2, _round(x / 2.0) * 2)


def plan_geometry(src_w: int, src_h: int, size: str, frame: str, crop_pos: float, fmt: str):
    """Output size and ffmpeg filters for the picture (after rotation).
    frame: "crop" = crop to 16:9, "keep" = keep the photo's shape."""
    notes = []
    target_w = SIZES.get(size)
    if frame == "crop":
        ch = min(src_h, _round(src_w * 9 / 16))
        cw = src_w if ch == _round(src_w * 9 / 16) else _round(src_h * 16 / 9)
        cw, ch = min(cw, src_w), min(ch, src_h)
        pos = min(1.0, max(0.0, float(crop_pos)))
        y = _round((src_h - ch) * pos)
        x = _round((src_w - cw) / 2)
        filters = [f"crop={cw}:{ch}:{x}:{y}"]
        base_w, base_h = cw, ch
    else:
        filters = []
        base_w, base_h = src_w, src_h
    out_w = target_w or base_w
    if out_w > base_w:
        out_w = base_w  # never enlarge
        notes.append("The frames are smaller than that size, so they were kept at their own size.")
    if fmt == "h264" and out_w > H264_MAX_W:
        out_w = H264_MAX_W
        notes.append(f"H.264 is limited to {H264_MAX_W} pixels wide for smooth playback; "
                     "use H.265 or ProRes for full resolution.")
    if fmt == "h265" and out_w > 8192:
        out_w = 8192
        notes.append("H.265 is limited to 8192 pixels wide, so the video was made 8192 wide.")
    out_h = _even(out_w * base_h / base_w)
    out_w = _even(out_w)
    # JPEGs are full-range; the video is standard BT.709 so every player shows it the same
    filters.append(f"scale={out_w}:{out_h}:flags=lanczos:out_color_matrix=bt709:out_range=tv")
    return out_w, out_h, filters, notes


def _orientation_filter(tag: int | None) -> list[str]:
    return {3: ["hflip", "vflip"], 6: ["transpose=1"], 8: ["transpose=2"]}.get(tag or 1, [])


class ExportJob:
    def __init__(self, session, settings: dict, emit):
        self.session = session
        self.s = settings
        self.emit = emit
        self.id = f"x{int(time.time() * 1000) % 10**9}"
        self.proc: subprocess.Popen | None = None
        self.cancelled = False
        self.thread: threading.Thread | None = None
        self.total = 0
        self.out_path: Path | None = None
        self.started = time.time()

    # ------------------------------------------------------------------
    def start(self):
        self.thread = threading.Thread(target=self._run, name="Export", daemon=True)
        self.thread.start()

    def cancel(self):
        self.cancelled = True
        p = self.proc
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass

    def _progress(self, done: int, stage: str = "encoding"):
        el = time.time() - self.started
        eta = (el / done * (self.total - done)) if done > 2 else None
        self.emit({"type": "tl_export_progress", "id": self.id, "done": done, "total": self.total,
                   "stage": stage, "eta": eta})

    def _finish(self, ok: bool, message: str, notes=None):
        self.emit({"type": "tl_export_done", "id": self.id, "ok": ok, "cancelled": self.cancelled,
                   "message": message, "path": str(self.out_path) if (ok and self.out_path) else None,
                   "notes": notes or [], "seconds": round(time.time() - self.started, 1)})
        try:
            self.session.log_line(f"Export {'finished' if ok else 'ended'}: {message}")
        except Exception:
            pass

    # ------------------------------------------------------------------
    def _source(self, f: dict, tmp: Path) -> Path | None:
        folder = self.session.folder
        if f.get("jpeg") and (folder / f["jpeg"]).exists():
            return folder / f["jpeg"]
        if f.get("raw") and (folder / f["raw"]).exists():
            data = raw_preview.preview_jpeg_from_file(folder / f["raw"])
            if data:
                p = tmp / f"raw_{f['n']:06d}.jpg"
                p.write_bytes(data)
                return p
        return None

    def _out_name(self, fmt: str, kept: int) -> Path:
        s = self.s
        every = float(s.get("every") or 1)
        bits = [self.session.name]
        if every > 1:
            bits.append(f"every {round(every, 2):g}")
        if fmt != "jpegseq":
            bits.append(f"{s.get('fps')}fps")
            bits.append({"full": "full res", "uhd": "4K", "hd": "1080p"}.get(s.get("size"), ""))
            if s.get("frame") == "crop":
                bits.append("16x9")
            bits.append({"prores422": "ProRes422", "prores422hq": "ProRes422HQ", "h264": "H264",
                         "h265": "H265"}[fmt])
            if s.get("deflicker"):
                bits.append("deflicker")
        else:
            bits.append(f"{kept} frames")
        name = re.sub(r'[/:\\]', "-", " - ".join(b for b in bits if b))
        out_dir = self.session.exports_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = FORMATS[fmt]["ext"]
        p = out_dir / f"{name}{ext}"
        k = 2
        while p.exists():
            p = out_dir / f"{name} ({k}){ext}"
            k += 1
        return p

    def _run(self):
        try:
            self._run_inner()
        except Exception as e:  # noqa: BLE001
            log.exception("export failed")
            self._finish(False, f"Export failed: {e}")

    def _run_inner(self):
        s = self.s
        fmt = s.get("format", "prores422")
        if fmt not in FORMATS:
            return self._finish(False, "Unknown export format.")
        frames = sorted(self.session.frames, key=lambda r: r["n"])
        frames = [f for f in frames if f.get("jpeg") or f.get("raw")]
        kept = kept_frames(frames, s.get("every", 1), s.get("first"), s.get("last"))
        if len(kept) < 2:
            return self._finish(False, "Fewer than 2 frames to export — check the range and 'keep every'.")
        self.total = len(kept)
        self.out_path = self._out_name(fmt, len(kept))
        log.info("export %s: %d frames -> %s", fmt, len(kept), self.out_path)
        if fmt == "jpegseq":
            return self._run_sequence(kept)

        ffmpeg = find_ffmpeg()
        if ffmpeg is None:
            return self._finish(False, FFMPEG_PROBLEM or "The video encoder (ffmpeg) wasn't found inside the app.")
        with tempfile.TemporaryDirectory(prefix="tl-export-") as td:
            tmp = Path(td)
            first_src = None
            skipped = 0
            i = 0
            for f in kept:
                if self.cancelled:
                    return self._finish(False, "Export cancelled.")
                src = self._source(f, tmp)
                if src is None:
                    skipped += 1
                    continue
                i += 1
                link = tmp / f"{i:06d}.jpg"
                try:
                    os.symlink(src, link)
                except OSError:
                    shutil.copyfile(src, link)
                first_src = first_src or src
            if i < 2:
                return self._finish(False, "Fewer than 2 frames could be read.")
            with Image.open(first_src) as im:
                w, h = im.size
                try:
                    tag = im.getexif().get(0x0112, 1)
                except Exception:
                    tag = 1
            if tag in (6, 8):
                w, h = h, w
            out_w, out_h, geo, notes = plan_geometry(w, h, s.get("size", "uhd"), s.get("frame", "keep"),
                                                     s.get("cropPos", 0.5), fmt)
            vf = _orientation_filter(tag)
            if s.get("deflicker"):
                vf.append("deflicker=mode=pm:size=10")
            vf += geo
            fps = str(s.get("fps") or 24)
            if fmt.startswith("prores"):
                vf.append("format=yuv422p10le")
                codec = ["-c:v", "prores_ks", "-profile:v", "3" if fmt == "prores422hq" else "2",
                         "-vendor", "apl0", "-bits_per_mb", "8000"]
            elif fmt == "h264":
                vf.append("format=yuv420p")
                codec = ["-c:v", "libx264", "-preset", "slow", "-crf", "16", "-profile:v", "high",
                         "-movflags", "+faststart"]
            else:
                vf.append("format=yuv420p")
                codec = ["-c:v", "libx265", "-preset", "medium", "-crf", "18", "-tag:v", "hvc1",
                         "-x265-params", "log-level=error", "-movflags", "+faststart"]
            filt = ",".join(vf)
            cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-noautorotate",
                   "-framerate", fps, "-start_number", "1", "-i", str(tmp / "%06d.jpg"),
                   "-vf", filt, *codec,
                   "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                   "-r", fps, "-an", "-progress", "pipe:1", "-nostats", str(self.out_path)]
            if sys.platform == "darwin" and shutil.which("nice"):
                cmd = ["nice", "-n", "10", *cmd]  # the camera always comes first
            log.info("ffmpeg: %s", " ".join(cmd))
            self.total = i
            self._progress(0)
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                         bufsize=1)
            err_tail: list[str] = []

            def read_err():
                for line in self.proc.stderr:
                    err_tail.append(line.rstrip())
                    del err_tail[:-30]
            threading.Thread(target=read_err, daemon=True).start()
            last = 0.0
            for line in self.proc.stdout:
                if line.startswith("frame="):
                    try:
                        done = int(line.split("=", 1)[1])
                    except ValueError:
                        continue
                    if time.time() - last > 0.4:
                        last = time.time()
                        self._progress(min(done, self.total))
            rc = self.proc.wait()
            if self.cancelled:
                try:
                    self.out_path.unlink()
                except OSError:
                    pass
                return self._finish(False, "Export cancelled.")
            if rc != 0 or not self.out_path.exists():
                log.error("ffmpeg failed (%s):\n%s", rc, "\n".join(err_tail))
                try:
                    self.out_path.unlink()
                except OSError:
                    pass
                return self._finish(False, "The video encoder stopped with an error: "
                                    + (err_tail[-1] if err_tail else f"code {rc}"))
            if skipped:
                notes.append(f"{skipped} frame(s) couldn't be read and were left out.")
            dur = i / float(fps)
            size_mb = self.out_path.stat().st_size / 1e6
            self._progress(self.total)
            return self._finish(True, f"{self.out_path.name} — {i} frames, {dur:.1f} s at {fps} fps, "
                                f"{out_w}×{out_h}, {size_mb:,.1f} MB" if size_mb < 10 else f"{out_w}×{out_h}, {size_mb:,.0f} MB", notes)

    def _run_sequence(self, kept: list[dict]):
        """A folder of the kept frames renamed 000001.jpg ... (originals untouched)."""
        out = self.out_path
        out.mkdir(parents=True)
        with_raw = bool(self.s.get("withRaw"))
        folder = self.session.folder
        i = 0
        for f in kept:
            if self.cancelled:
                shutil.rmtree(out, ignore_errors=True)
                return self._finish(False, "Export cancelled.")
            src = folder / f["jpeg"] if f.get("jpeg") else None
            if src is None or not src.exists():
                continue
            i += 1
            shutil.copy2(src, out / f"{i:06d}.jpg")
            if with_raw and f.get("raw") and (folder / f["raw"]).exists():
                ext = Path(f["raw"]).suffix.lower()
                shutil.copy2(folder / f["raw"], out / f"{i:06d}{ext}")
            if i % 5 == 0:
                self._progress(i, "copying")
        self._progress(self.total, "copying")
        return self._finish(True, f"{out.name} — {i} frames{' + RAW files' if with_raw else ''}")
