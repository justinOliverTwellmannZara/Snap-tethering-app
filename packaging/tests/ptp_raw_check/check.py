import ctypes, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent.parent / "native_service"))
import ptp_raw
H = ctypes.CDLL(str(HERE / "harness.so"))
for f in ("make_camera",): getattr(H, f).restype = ctypes.c_void_p
for f in ("sizeof_params_head","off_tid","off_data","sizeof_container","sizeof_handler"): getattr(H,f).restype = ctypes.c_size_t
H.tid.argtypes = [ctypes.c_void_p]; H.libgphoto2_does_something.argtypes = [ctypes.c_void_p]
print("layout C vs ctypes:",
      H.off_data(), ptp_raw.PTPParamsHead.data.offset, "|", H.off_tid(), ptp_raw.PTPParamsHead.transaction_id.offset, "|",
      H.sizeof_params_head(), ctypes.sizeof(ptp_raw.PTPParamsHead), "|", H.sizeof_container(), ctypes.sizeof(ptp_raw.PTPContainer), "|",
      H.sizeof_handler(), ctypes.sizeof(ptp_raw.PTPDataHandler))
assert H.off_data()==ptp_raw.PTPParamsHead.data.offset and H.off_tid()==ptp_raw.PTPParamsHead.transaction_id.offset
assert H.sizeof_container()==ctypes.sizeof(ptp_raw.PTPContainer) and H.sizeof_handler()==ctypes.sizeof(ptp_raw.PTPDataHandler)
camptr = H.make_camera()
class FakeSwig:  # python-gphoto2 objects: int(obj.this) is the C pointer
    def __init__(s, p): s.this = p
s = ptp_raw.RawSession(FakeSwig(camptr))
print("ok:", s.ok, s.reason)
code, data = s.get_data(0x9203); print("before verify:", hex(code), data)
b = s.transaction_id; H.libgphoto2_does_something(camptr); print("verified:", s.verify(b))
t0 = H.tid(camptr)
code, data = s.get_data(0x9203)
print("code", hex(code), "len", len(data), "request tid", H.last_tid(), "counter", t0, "->", H.tid(camptr), "opcode", hex(H.last_code()))
jpeg, info = ptp_raw.parse_nikon_liveview(data); print("jpeg", jpeg[:4].hex(), len(jpeg), info)
H.set_focus(1000, 800, 1); code, data = s.get_data(0x9203); print(ptp_raw.parse_nikon_liveview(data)[1])
H.set_notliveview(1); code, data = s.get_data(0x9203); print("not live view:", hex(code), data)
# a bad pointer is refused rather than used
z = (ctypes.c_char * 64)(); print("garbage refused:", ptp_raw.RawSession(FakeSwig(ctypes.addressof(z))).reason)
