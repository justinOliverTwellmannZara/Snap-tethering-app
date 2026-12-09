"""
Applies EXIF orientation to generate a correctly-oriented preview image.

Critical constraint from spec: the original file on disk must NEVER be
rotated or modified. This module only ever operates on an in-memory copy
and returns new bytes for the browser preview; the saved file on disk
(written by file_manager.save_bytes_safely) is the untouched original.
"""
from __future__ import annotations

import io
from PIL import Image, ImageOps


class OrientationError(Exception):
    pass


def _draft_for(img, max_dimension: int):
    """Let the JPEG decoder decode straight at a reduced size (1/2, 1/4, 1/8):
    the smallest one whose long edge is still at least 90% of max_dimension.
    Asks with the image's own proportions -- Pillow compares width AND height,
    so the square box 4.7 used never reduced a 3:2 frame (a D810 small JPEG
    was decoded at full size, ~5x slower). Fit-view previews come out about
    1840 px instead of 2000; zoom always uses the camera's full JPEG."""
    try:
        w, h = img.size
        long_edge = max(w, h)
        target = max(1, int(max_dimension * 0.9))
        if long_edge <= target:
            return
        img.draft("RGB", (-(-target * w // long_edge), -(-target * h // long_edge)))
    except Exception:
        pass  # not a JPEG / draft unsupported: full decode, just slower


def _shrink(img, max_dimension: int):
    """In-place downscale to max_dimension on the long edge. reducing_gap
    (Pillow 7+) shrinks by a whole factor first, then Lanczos for the rest --
    visually the same, noticeably faster on a 36 MP file."""
    try:
        img.thumbnail((max_dimension, max_dimension), Image.LANCZOS, reducing_gap=2.0)
    except TypeError:  # older Pillow
        img.thumbnail((max_dimension, max_dimension), Image.LANCZOS)


def render_oriented_preview_jpeg(source_bytes: bytes, max_dimension: int = 2000,
                                  quality: int = 88) -> bytes:
    """Return downscaled, upright JPEG bytes for fast preview display.

    - Reads EXIF orientation and applies it so the pixels are upright
      (ImageOps.exif_transpose handles all 8 EXIF orientation values).
    - Downscales to max_dimension on the long edge so a 36-45MP source
      doesn't get pushed over the websocket at full resolution for what
      is, at this stage, just a fast preview.
    - Never writes back to the source file; operates entirely in memory.
    """
    try:
        with Image.open(io.BytesIO(source_bytes)) as img:
            # Ask the JPEG decoder to decode at roughly the target size
            # directly (libjpeg supports fast 1/2, 1/4, 1/8-scale IDCT
            # decoding) instead of fully decoding the source resolution
            # (often 24-45MP) and immediately throwing most of it away on
            # resize. Confirmed via timing this was the actual dominant
            # cost of preview/thumbnail generation (~1s per image on this
            # hardware) -- draft() is a no-op for non-JPEG sources or
            # this Pillow build, so it's always safe to call.
            _draft_for(img, max_dimension)
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            # reducing_gap: shrink by a whole factor first, then Lanczos the
            # rest -- visually the same, about a third faster on a 36 MP file.
            _shrink(img, max_dimension)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=quality)
            return out.getvalue()
    except Exception as exc:  # noqa: BLE001 - surfaced to caller as a clear error
        raise OrientationError(str(exc)) from exc


def render_preview_and_thumb(source_bytes: bytes, max_dimension: int = 2000, quality: int = 88,
                             thumb_dimension: int = 320, thumb_quality: int = 75,
                             decoded=None):
    """One decode of a new camera JPEG -> (preview bytes, thumbnail bytes,
    EXIF orientation tag). The filmstrip thumbnail is made from the preview
    instead of decoding the 36 MP original a second time. In-memory only;
    the file on disk is never touched.

    `decoded`: a StreamingJpegPreview that already decoded the file while it
    was downloading; used if it succeeded, otherwise the bytes are decoded."""
    try:
        img = decoded.result() if decoded is not None else None
        if img is not None:
            tag = decoded.orientation
        else:
            img = Image.open(io.BytesIO(source_bytes))
            try:
                tag = img.getexif().get(0x0112)
            except Exception:
                tag = None
            _draft_for(img, max_dimension)
        with img:
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            _shrink(img, max_dimension)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=quality)
            thumb = img.copy()
            _shrink(thumb, thumb_dimension)
            tout = io.BytesIO()
            thumb.save(tout, format="JPEG", quality=thumb_quality)
            return out.getvalue(), tout.getvalue(), tag
    except Exception as exc:  # noqa: BLE001
        raise OrientationError(str(exc)) from exc


class StreamingJpegPreview:
    """Decode a camera JPEG (at the reduced size the preview needs) WHILE it is
    still being downloaded, on its own thread, so by the time the last piece is
    off the card the picture is already decoded. Feed it the pieces in order,
    then close(). result() is the decoded image, or None if anything went wrong
    -- the caller then simply decodes the finished file the normal way."""

    def __init__(self, max_dimension: int = 2000):
        import queue
        import threading
        self._max = max_dimension
        self._q = queue.Queue()
        self._done = threading.Event()
        self._image = None
        self.orientation = None
        threading.Thread(target=self._run, name="stream-decode", daemon=True).start()

    def feed(self, chunk) -> None:
        self._q.put(bytes(chunk))

    def close(self) -> None:
        self._q.put(None)

    def result(self, timeout: float = 10.0):
        if not self._done.wait(timeout):
            return None
        return self._image

    def _run(self):
        buf = bytearray()
        im = dec = None
        finished = ok = False
        try:
            while True:
                chunk = self._q.get()
                if chunk is None:
                    break
                if finished:
                    continue
                buf += chunk
                if im is None:
                    try:
                        im = Image.open(io.BytesIO(bytes(buf)))
                    except Exception:
                        if len(buf) > 8 * 1024 * 1024:
                            raise
                        continue  # header not complete yet
                    if im.format not in ("JPEG", "MPO"):
                        raise ValueError("not a JPEG")
                    try:
                        self.orientation = im.getexif().get(0x0112)
                    except Exception:
                        self.orientation = None
                    _draft_for(im, self._max)
                    if len(im.tile) != 1:
                        raise ValueError("unexpected JPEG layout")
                    tile = im.tile[0]
                    im.load_prepare()
                    dec = Image._getdecoder(im.mode, tile[0], tile[3], im.decoderconfig)
                    dec.setimage(im.im, tile[1])
                    del buf[:tile[2]]
                n, err = dec.decode(bytes(buf))
                if n < 0:
                    if err < 0:
                        raise ValueError(f"decoder error {err}")
                    finished = ok = True
                    buf = bytearray()
                else:
                    del buf[:n]
        except Exception:
            ok = False
        finally:
            if dec is not None:
                try:
                    dec.cleanup()
                except Exception:
                    pass
            if ok and im is not None:
                im.tile = []
                self._image = im
            self._done.set()


def get_long_edge(source_bytes: bytes) -> int | None:
    """Return the longer of width/height, without decoding pixel data
    (just reads the header) -- used to decide whether a small embedded
    camera preview is actually big enough to use for the main display,
    or too small and better to fall back to the full file."""
    try:
        with Image.open(io.BytesIO(source_bytes)) as img:
            return max(img.size)
    except Exception:
        return None


def detect_orientation_tag(source_bytes: bytes) -> int | None:
    """Return the raw EXIF orientation tag value (1-8) if present, else None.

    Exposed separately for diagnostics ("orientation metadata" /
    "orientation operation performed" fields in the diagnostics panel spec).
    """
    try:
        with Image.open(io.BytesIO(source_bytes)) as img:
            exif = img.getexif()
            return exif.get(0x0112)  # Orientation tag
    except Exception:
        return None
