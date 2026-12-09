"""
Direct PTP requests on the camera session libgphoto2 already has open.

Why: libgphoto2's capture_preview() returns only the JPEG of a Nikon live view
frame. The camera sends a header in front of it (384 bytes on the D810, D500,
D850 and Z bodies) with where the focus point is, how big it is, and the
coordinate system the camera uses to move it -- exactly what's needed to draw
the focus point and to move it with a click. libgphoto2 doesn't hand that
header out and doesn't export its own PTP functions, so this module runs the
one request needed (Nikon GetLiveViewImg, 0x9203) itself, through the USB
functions libgphoto2 keeps in its session (PTPParams), the same way
libgphoto2's ptp_transaction_new() does.

Safety: every structure used here is checked against libgphoto2 2.5.23 - 2.5.34
(identical in all of them), and before it's ever used the session is verified
on the live camera: the fields must hold sane values AND libgphoto2's own
transaction counter must be seen to advance when libgphoto2 talks to the
camera. If anything doesn't match, this stays off and live view simply runs
without the focus point display (as in 4.9). It only ever READS a live view
frame; moving the focus point goes through libgphoto2's normal settings.
"""
from __future__ import annotations

import ctypes
import logging
import re

log = logging.getLogger("ptp_raw")

PTP_RC_OK = 0x2001
PTP_RC_DeviceBusy = 0x2019
PTP_RC_NIKON_NotLiveView = 0xA00B
PTP_OC_NIKON_GetLiveViewImg = 0x9203
PTP_DP_GETDATA = 0x0002
PTP_ERROR_RESP_EXPECTED = 0x02FD
PTP_ERROR_CANCEL = 0x02FB
PTP_ERROR_IO = 0x02FF
PTP_ERROR_NODEVICE = 0x02F9


class PTPContainer(ctypes.Structure):  # ptp.h struct _PTPContainer
    _fields_ = [("Code", ctypes.c_uint16), ("SessionID", ctypes.c_uint32), ("Transaction_ID", ctypes.c_uint32),
                ("Param1", ctypes.c_uint32), ("Param2", ctypes.c_uint32), ("Param3", ctypes.c_uint32),
                ("Param4", ctypes.c_uint32), ("Param5", ctypes.c_uint32), ("Nparam", ctypes.c_uint8)]


GetFunc = ctypes.CFUNCTYPE(ctypes.c_uint16, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong,
                           ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
PutFunc = ctypes.CFUNCTYPE(ctypes.c_uint16, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p)


class PTPDataHandler(ctypes.Structure):  # ptp.h PTPDataHandler
    _fields_ = [("getfunc", GetFunc), ("putfunc", PutFunc), ("priv", ctypes.c_void_p)]


SendReq = ctypes.CFUNCTYPE(ctypes.c_uint16, ctypes.c_void_p, ctypes.POINTER(PTPContainer), ctypes.c_int)
GetResp = ctypes.CFUNCTYPE(ctypes.c_uint16, ctypes.c_void_p, ctypes.POINTER(PTPContainer))
GetData = ctypes.CFUNCTYPE(ctypes.c_uint16, ctypes.c_void_p, ctypes.POINTER(PTPContainer),
                           ctypes.POINTER(PTPDataHandler))


class PTPParamsHead(ctypes.Structure):  # the start of ptp.h struct _PTPParams
    _fields_ = [("device_flags", ctypes.c_uint32), ("byteorder", ctypes.c_uint8), ("maxpacketsize", ctypes.c_uint16),
                ("sendreq_func", ctypes.c_void_p), ("senddata_func", ctypes.c_void_p),
                ("getresp_func", ctypes.c_void_p), ("getdata_func", ctypes.c_void_p),
                ("event_check", ctypes.c_void_p), ("event_check_queue", ctypes.c_void_p),
                ("event_wait", ctypes.c_void_p), ("cancelreq_func", ctypes.c_void_p),
                ("devstatreq_func", ctypes.c_void_p), ("error_func", ctypes.c_void_p),
                ("debug_func", ctypes.c_void_p), ("data", ctypes.c_void_p),
                ("transaction_id", ctypes.c_uint32), ("session_id", ctypes.c_uint32)]


class CameraStruct(ctypes.Structure):  # gphoto2-camera.h struct _Camera
    _fields_ = [("port", ctypes.c_void_p), ("fs", ctypes.c_void_p), ("functions", ctypes.c_void_p),
                ("pl", ctypes.c_void_p), ("pc", ctypes.c_void_p)]


def camera_pointer(cam) -> int | None:
    """The C Camera* behind a python-gphoto2 Camera object (SWIG)."""
    for get in (lambda: int(cam.this), lambda: int(cam)):
        try:
            v = get()
            if v:
                return v
        except Exception:
            pass
    for text in (lambda: repr(cam.this), lambda: repr(cam)):
        try:
            m = re.search(r"at (0x[0-9a-fA-F]+)", text())
            if m and int(m.group(1), 16):
                return int(m.group(1), 16)
        except Exception:
            pass
    return None


class RawSession:
    """Live view frames with their header, on libgphoto2's open session."""

    def __init__(self, cam):
        self.ok = False
        self.reason = ""
        self._cam = cam  # keep the python object (and so the session) alive
        ptr = camera_pointer(cam)
        if not ptr:
            self.reason = "no camera pointer"
            return
        camera = CameraStruct.from_address(ptr)
        if not (camera.port and camera.fs and camera.functions and camera.pl):
            self.reason = "camera structure not as expected"
            return
        self._pl = camera.pl
        p = PTPParamsHead.from_address(camera.pl)
        if p.byteorder not in (0x0F, 0xF0):
            self.reason = f"byte order field {p.byteorder:#x}"
            return
        if p.maxpacketsize not in (64, 512, 1024):
            self.reason = f"packet size field {p.maxpacketsize}"
            return
        if not (p.sendreq_func and p.getresp_func and p.getdata_func and p.data):
            self.reason = "session functions missing"
            return
        if not (0 < p.session_id < 0x10000) or not (0 < p.transaction_id < 50_000_000):
            self.reason = f"session {p.session_id} / transaction {p.transaction_id} out of range"
            return
        self._p = p
        self._sendreq = SendReq(p.sendreq_func)
        self._getdata = GetData(p.getdata_func)
        self._getresp = GetResp(p.getresp_func)
        self.verified = False
        self.ok = True

    @property
    def transaction_id(self) -> int:
        return self._p.transaction_id

    def verify(self, before: int) -> bool:
        """libgphoto2 talked to the camera since `before` was read: its
        transaction counter (which we're about to use too) must have moved on
        by a few steps -- proof that this really is its live session."""
        after = self._p.transaction_id
        self.verified = 0 < after - before <= 8
        if not self.verified:
            self.ok = False
            self.reason = f"transaction counter {before} -> {after}"
        return self.verified

    def get_data(self, opcode: int, timeout_note: str = "") -> tuple[int, bytes | None]:
        """One PTP request with a data-in phase (as ptp_transaction_new does)."""
        if not (self.ok and self.verified):
            return PTP_ERROR_IO, None
        p = self._p
        c = PTPContainer()
        c.Code = opcode
        c.Nparam = 0
        c.Transaction_ID = p.transaction_id
        p.transaction_id = (p.transaction_id + 1) & 0xFFFFFFFF
        c.SessionID = p.session_id
        expected = c.Transaction_ID
        chunks: list[bytes] = []

        def put(_params, _priv, n, data):
            chunks.append(ctypes.string_at(data, n))
            return PTP_RC_OK

        handler = PTPDataHandler(GetFunc(), PutFunc(put), None)
        ret = self._sendreq(self._pl, ctypes.byref(c), PTP_DP_GETDATA)
        if ret != PTP_RC_OK:
            return ret, None
        ret = self._getdata(self._pl, ctypes.byref(c), ctypes.byref(handler))
        if ret != PTP_RC_OK:
            return ret, None
        tries = 3
        while tries > 0:
            tries -= 1
            ret = self._getresp(self._pl, ctypes.byref(c))
            if ret == PTP_ERROR_RESP_EXPECTED:
                tries += 1
                continue
            if ret != PTP_RC_OK:
                return ret, None
            if c.Transaction_ID < expected:  # an old reply: read the next one
                tries += 1
                continue
            break
        return c.Code, b"".join(chunks)


def parse_nikon_liveview(data: bytes):
    """(jpeg, info) from a Nikon GetLiveViewImg answer. info has the focus
    point in the camera's live view coordinates ("whole" size), or None if the
    header isn't the 384-byte kind this knows (D600/D610/D750/D810/D500/D850/Z)."""
    soi = data.find(b"\xff\xd8\xff")
    if soi < 0:
        return None, None
    jpeg = data[soi:]
    if soi < 64:
        return jpeg, None

    def u16(o):
        return (data[o] << 8) | data[o + 1]

    info = {"lvW": u16(8), "lvH": u16(10), "W": u16(12), "H": u16(14),
            "w": u16(24), "h": u16(26), "x": u16(28), "y": u16(30),
            "focused": data[48] != 1, "header": soi}
    ok = (0 < info["W"] < 20000 and 0 < info["H"] < 20000 and 0 < info["x"] <= info["W"]
          and 0 < info["y"] <= info["H"] and 0 < info["w"] <= info["W"] and 0 < info["h"] <= info["H"])
    return jpeg, (info if ok else None)
