"""
Fast preview for RAW-only shooting: pull the JPEG the camera itself embeds in
every NEF, straight out of the file's TIFF structure.

A Nikon NEF is a TIFF file. Besides the RAW sensor data it carries the camera's
own JPEG rendering of the shot -- on the D800/D810/D850 a full-size one
("JpgFromRaw", 7360 x 4912 on a D810) -- plus a small preview and a thumbnail.
Showing that JPEG needs no RAW decoding at all: finding it takes a few
milliseconds, and decoding it is the same as decoding a camera JPEG. This is how
Photo Mechanic and Capture One show RAW-only shots instantly.

Pure Python, no exiftool, no third-party libraries. Reads only; the NEF on disk
is never changed.
"""
from __future__ import annotations

import io
import struct
from typing import Optional

_JPEG_START = 0x0201      # JPEGInterchangeFormat / JpgFromRawStart
_JPEG_LENGTH = 0x0202     # JPEGInterchangeFormatLength / JpgFromRawLength
_STRIP_OFFSETS = 0x0111
_STRIP_COUNTS = 0x0117
_COMPRESSION = 0x0103
_SUB_IFDS = 0x014A
_EXIF_IFD = 0x8769
_ORIENTATION = 0x0112
_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}


def _parse(data: bytes):
    """Yield every IFD's entries as {tag: [values]} (integer types only)."""
    if len(data) < 8:
        return
    bo = data[:2]
    if bo == b"II":
        e = "<"
    elif bo == b"MM":
        e = ">"
    else:
        return
    if struct.unpack(e + "H", data[2:4])[0] != 42:
        return
    todo = [struct.unpack(e + "I", data[4:8])[0]]
    seen = set()
    while todo and len(seen) < 64:
        off = todo.pop(0)
        if off in seen or off <= 0 or off + 2 > len(data):
            continue
        seen.add(off)
        n = struct.unpack(e + "H", data[off:off + 2])[0]
        if n > 1000 or off + 2 + n * 12 + 4 > len(data):
            continue
        entries = {}
        for i in range(n):
            p = off + 2 + i * 12
            tag, typ, count = struct.unpack(e + "HHI", data[p:p + 8])
            size = _TYPE_SIZES.get(typ, 0) * count
            if typ not in (3, 4, 13) or count == 0 or count > 256:
                continue
            fmt = "H" if typ == 3 else "I"
            vp = p + 8 if size <= 4 else struct.unpack(e + "I", data[p + 8:p + 12])[0]
            if vp + size > len(data):
                continue
            entries[tag] = list(struct.unpack(e + fmt * count, data[vp:vp + size]))
        yield entries
        for tag in (_SUB_IFDS, _EXIF_IFD):
            todo.extend(entries.get(tag, []))
        nxt = struct.unpack(e + "I", data[off + 2 + n * 12:off + 2 + n * 12 + 4])[0]
        if nxt:
            todo.append(nxt)


def find_embedded_jpeg(data: bytes):
    """Return (jpeg_bytes, orientation) for the largest JPEG embedded in a
    TIFF-based RAW, or (None, None)."""
    best = None
    orientation = None
    for ifd in _parse(data):
        if orientation is None and _ORIENTATION in ifd:
            orientation = ifd[_ORIENTATION][0]
        spans = []
        if _JPEG_START in ifd and _JPEG_LENGTH in ifd:
            spans.append((ifd[_JPEG_START][0], ifd[_JPEG_LENGTH][0]))
        if ifd.get(_COMPRESSION, [0])[0] in (6, 7) and _STRIP_OFFSETS in ifd and _STRIP_COUNTS in ifd \
                and len(ifd[_STRIP_OFFSETS]) == 1:
            spans.append((ifd[_STRIP_OFFSETS][0], ifd[_STRIP_COUNTS][0]))
        for start, length in spans:
            if length > 1000 and start + length <= len(data) and data[start:start + 2] == b"\xff\xd8":
                if best is None or length > best[1]:
                    best = (start, length)
    if best is None:
        return None, orientation
    start, length = best
    return data[start:start + length], orientation


def with_orientation(jpeg: bytes, orientation: Optional[int]) -> bytes:
    """The embedded JPEG usually has no rotation information of its own (it is
    in the NEF). Add a minimal EXIF block carrying the NEF's orientation, so the
    preview, the 100% zoom and the browser all show portrait shots upright."""
    if not orientation or orientation == 1 or jpeg[:2] != b"\xff\xd8":
        return jpeg
    if jpeg[2:4] == b"\xff\xe1" and jpeg[6:10] == b"Exif":
        return jpeg  # has its own EXIF already
    try:
        from PIL import Image
        exif = Image.Exif()
        exif[_ORIENTATION] = int(orientation)
        blob = exif.tobytes()
        if not blob.startswith(b"Exif\x00\x00"):
            blob = b"Exif\x00\x00" + blob
        if len(blob) + 2 > 0xFFFF:
            return jpeg
        return jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(blob) + 2) + blob + jpeg[2:]
    except Exception:
        return jpeg


def preview_jpeg(data: bytes) -> Optional[bytes]:
    """Camera's own JPEG from a NEF, upright-tagged, or None."""
    jpeg, orientation = find_embedded_jpeg(data)
    if jpeg is None:
        return None
    return with_orientation(jpeg, orientation)


def preview_jpeg_from_file(path) -> Optional[bytes]:
    with open(path, "rb") as f:
        return preview_jpeg(f.read())


def make_test_nef(jpeg: bytes, orientation: int = 1, raw_padding: int = 0) -> bytes:
    """A minimal NEF-shaped TIFF (IFD0 -> SubIFD with a full-size JPEG, then fake
    sensor data) -- used by the fake camera in packaging/tests."""
    out = io.BytesIO()
    le = "<"
    ifd0_off = 8
    ifd0_n = 2
    ifd0_size = 2 + ifd0_n * 12 + 4
    sub_off = ifd0_off + ifd0_size
    sub_n = 3
    sub_size = 2 + sub_n * 12 + 4
    jpeg_off = sub_off + sub_size
    out.write(b"II" + struct.pack(le + "HI", 42, ifd0_off))
    out.write(struct.pack(le + "H", ifd0_n))
    out.write(struct.pack(le + "HHIHH", _ORIENTATION, 3, 1, orientation, 0))
    out.write(struct.pack(le + "HHII", _SUB_IFDS, 4, 1, sub_off))
    out.write(struct.pack(le + "I", 0))
    out.write(struct.pack(le + "H", sub_n))
    out.write(struct.pack(le + "HHIHH", _COMPRESSION, 3, 1, 6, 0))
    out.write(struct.pack(le + "HHII", _JPEG_START, 4, 1, jpeg_off))
    out.write(struct.pack(le + "HHII", _JPEG_LENGTH, 4, 1, len(jpeg)))
    out.write(struct.pack(le + "I", 0))
    out.write(jpeg)
    if raw_padding > 0:
        out.write(bytes(raw_padding))
    return out.getvalue()
