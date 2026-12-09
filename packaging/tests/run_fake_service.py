"""Run the real CameraTether service against the fake camera (see fake_gphoto2/).
Also fakes the Nikon AF metadata (a synthetic camera JPEG has no maker notes):
shot numbers ending in 0/5 -> manual focus; odd -> point A1; even -> C6."""
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "fake_gphoto2"))
service = HERE.parent.parent / "native_service"
sys.path.insert(0, str(service))
os.chdir(service)

import config  # noqa: E402
config.DEFAULT_DESTINATION = Path(os.environ.get("FAKE_DEST", "/tmp/fakedest"))
config.RAW_DEFER_IDLE_SEC = float(os.environ.get("FAKE_RAW_IDLE", "1.0"))
config.LCD_REVIEW_HOLD_SEC = float(os.environ.get("FAKE_HOLD", "2.0"))

import focus  # noqa: E402


def fake_meta(path):
    m = re.search(r"(\d+)", Path(path).stem)
    n = int(m.group(1)) if m else 1
    from PIL import Image
    if str(path).lower().endswith(".nef"):  # (exiftool reads real NEFs directly)
        import raw_preview
        orient = raw_preview.find_embedded_jpeg(Path(path).read_bytes())[1] or 1
    else:
        with Image.open(path) as im:
            orient = im.getexif().get(0x0112, 1)
    if n % 5 == 0:
        return {"Model": "NIKON D810", "FocusMode": "Manual", "PrimaryAFPoint": "(none)", "Orientation": orient}
    return {"Model": "NIKON D810", "AFAreaMode": "Single Area", "FocusMode": "AF-S",
            "PrimaryAFPoint": "A1" if n % 2 else "C6 (Center)", "AFPointsUsed": "A1" if n % 2 else "C6",
            "Orientation": orient}


focus.read_af_metadata = fake_meta

# Live view frames read directly (ptp_raw.RawSession, which needs the real C
# libgphoto2 session -- tested on its own against libgphoto2's ptp.h):
# here the fake camera answers GetLiveViewImg itself, header included.
import ptp_raw  # noqa: E402
import gphoto2 as _fake_gp  # noqa: E402


class _FakeRaw:
    def __init__(self, cam):
        self.ok = os.environ.get("FAKE_RAW_LV", "1") == "1"
        self.reason = "" if self.ok else "no camera pointer"
        self.verified = False

    @property
    def transaction_id(self):
        return _fake_gp._lv["tid"]

    def verify(self, before):
        self.verified = 0 < _fake_gp._lv["tid"] - before <= 8
        return self.verified

    def get_data(self, opcode):
        return _fake_gp.raw_liveview()


ptp_raw.RawSession = _FakeRaw

# RAW VIEW: the fake NEF is b"NEF-" + the JPEG; "decode" it into a
# recognisably different (inverted) picture so the test can tell RAW from JPEG.
import raw_render  # noqa: E402


def fake_decode(raw_path, out):
    import io
    import time
    from PIL import Image, ImageOps
    import raw_preview
    jpeg, _o = raw_preview.find_embedded_jpeg(Path(raw_path).read_bytes())
    if jpeg is None:
        return False
    time.sleep(0.5)  # decoding is slow
    im = ImageOps.invert(Image.open(io.BytesIO(jpeg)).convert("RGB"))
    im.save(out, "JPEG", quality=85)
    return True


raw_render._decode_with_sips = fake_decode
if os.environ.get("FAKE_RETRY_MAX"):  # shorter safety-net timings for tests
    import camera_worker  # noqa: E402
    camera_worker.CameraWorker._RETRY_MAX_CARD = int(os.environ["FAKE_RETRY_MAX"])
    camera_worker.CameraWorker._RETRY_DELAYS = (0.3, 0.5, 1.0)
if os.environ.get("FAKE_TL_AUTO_RESUME"):  # TimeLapse Mode: shorter auto-resume for tests
    import tl_config  # noqa: E402
    tl_config.AUTO_RESUME_SEC = float(os.environ["FAKE_TL_AUTO_RESUME"])
import main  # noqa: E402
main.main()
