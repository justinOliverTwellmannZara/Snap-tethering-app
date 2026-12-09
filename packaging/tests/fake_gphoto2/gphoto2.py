"""Minimal stand-in for python-gphoto2, for testing CameraTether without a camera.

Simulates a Nikon D810 in events mode:
  * trigger_capture() queues FILE_ADDED events for DSC_nnnn.JPG + .NEF
  * touching $FAKE_CAM_DIR/shoot simulates the physical shutter
  * every 3rd shot is a portrait (EXIF Orientation 6)
It records every config write to $FAKE_CAM_DIR/config_log.txt so tests can see
what the service asked the camera to do.
"""
import io
import os
import threading
import time

from PIL import Image, ImageDraw

GP_OK = 0
GP_ERROR = -1
GP_ERROR_TIMEOUT = -10
GP_ERROR_CAMERA_BUSY = -110
GP_ERROR_NOT_SUPPORTED = -6
GP_ERROR_BAD_PARAMETERS = -2
GP_ERROR_MODEL_NOT_FOUND = -105
GP_WIDGET_WINDOW, GP_WIDGET_SECTION, GP_WIDGET_TEXT, GP_WIDGET_RANGE = 0, 1, 2, 3
GP_WIDGET_TOGGLE, GP_WIDGET_RADIO, GP_WIDGET_MENU, GP_WIDGET_BUTTON, GP_WIDGET_DATE = 4, 5, 6, 7, 8
GP_EVENT_UNKNOWN = 0
GP_EVENT_TIMEOUT = 1
GP_EVENT_FILE_ADDED = 2
GP_EVENT_CAPTURE_COMPLETE = 4
_other_events = []  # (type, data): capture complete / property notices
GP_FILE_TYPE_PREVIEW = 0
GP_FILE_TYPE_NORMAL = 1

CAM_DIR = os.environ.get("FAKE_CAM_DIR", "/tmp/fakecam")
os.makedirs(CAM_DIR, exist_ok=True)
W, H = int(os.environ.get("FAKE_W", "7360")), int(os.environ.get("FAKE_H", "4912"))

_lock = threading.Lock()
_events = []
_files = {}
_counter = [int(os.environ.get("FAKE_START", "100"))]
# timing realism (all off by default): camera busy after a shot, card write
# delay before the files are announced, USB transfer time per JPEG
BUSY_SEC = float(os.environ.get("FAKE_BUSY_MS", "0")) / 1000.0
WRITE_SEC = float(os.environ.get("FAKE_WRITE_MS", "0")) / 1000.0
XFER_SEC = float(os.environ.get("FAKE_XFER_MS", "0")) / 1000.0
_busy_until = [0.0]
# photos already on the card, and what reading one file's details costs: the real
# libgphoto2 reads the whole folder the first time a new photo lands in it
EXISTING = int(os.environ.get("FAKE_EXISTING", "0"))
PER_FILE_SEC = float(os.environ.get("FAKE_INFO_MS", "3")) / 1000.0
FOLDER = "/store_00010001/DCIM/100ND810"
_listed = set()


def _list_cost(folder):
    if folder not in _listed:
        _listed.add(folder)
        if EXISTING:
            _log(f"LIST {folder} ({EXISTING} files)")
            time.sleep(EXISTING * PER_FILE_SEC)
_config = {"applicationmode": "Application Mode 0", "opcode": "0x1001", "controlmode": "0", "recordingmedia": "Card", "capturetarget": "Memory card", "imagereview": "Off",
           "batterylevel": os.environ.get("FAKE_BATTERY", "87%"), "iso": "100", "f-number": "f/8", "shutterspeed": "0.0080s",
           "viewfinder": "0", "autofocusdrive": "0", "changeafarea": "0x0", "liveviewimagezoomratio": "Entire Display",
           # the rest of the camera's config tree (the "All camera settings" list)
           "datetime": 1764000000, "focusmode": "AF-S", "exposurecompensation": "0", "flashmode": "Fill flash",
           "colortemperature": 5500.0, "longexpnr": 0, "artist": "", "serialnumber": "3001234",
           "resetmenu": None}

# section -> [(name, widget type)]; batterylevel etc. read-only
_TREE = [
    ("settings", "Camera Settings", [("datetime", 8), ("artist", 2), ("longexpnr", 4), ("resetmenu", 7)]),
    ("imgsettings", "Image Settings", [("iso", 5), ("colortemperature", 3)]),
    ("capturesettings", "Capture Settings", [("f-number", 5), ("shutterspeed", 5), ("focusmode", 5),
                                             ("exposurecompensation", 5), ("flashmode", 6), ("capturetarget", 5),
                                             ("imagereview", 5)]),
    ("actions", "Camera Actions", [("autofocusdrive", 4), ("viewfinder", 4)]),
    ("status", "Camera Status Information", [("batterylevel", 2), ("serialnumber", 2)]),
]
_TYPES = {n: t for _, _, kids in _TREE for n, t in kids}
_READONLY = {"batterylevel", "serialnumber"}


class GPhoto2Error(Exception):
    def __init__(self, code, msg=""):
        super().__init__(msg or f"gphoto2 error {code}")
        self.code = code
        self.string = msg


def _log(line):
    with open(os.path.join(CAM_DIR, "config_log.txt"), "a") as f:
        f.write(f"{time.time():.3f} {line}\n")


_jpeg_cache = {}


_REAL_JPEG = os.environ.get("FAKE_JPEG_FILE")


def _make_jpeg(n, portrait):
    if _REAL_JPEG:  # a real photo-like file: realistic decode cost
        key = ("file", 0)
        if key not in _jpeg_cache:
            with open(_REAL_JPEG, "rb") as f:
                _jpeg_cache[key] = f.read()
        return _jpeg_cache[key]
    # Rendering a 36 MP test image takes ~1 s of CPU; the fake runs inside the
    # service's own process, so reuse a few variants instead of drawing every shot
    # (that would slow the real code down and skew speed measurements).
    key = (n % 6, portrait)
    if key not in _jpeg_cache:
        _jpeg_cache[key] = _draw_jpeg(n, portrait)
    return _jpeg_cache[key]


def _draw_jpeg(n, portrait):
    img = Image.new("RGB", (W, H), (40 + n * 13 % 120, 60, 90))
    d = ImageDraw.Draw(img)
    step = 160
    for x in range(0, W, step):
        d.line([(x, 0), (x, H)], fill=(90, 90, 90), width=3)
    for y in range(0, H, step):
        d.line([(0, y), (W, y)], fill=(90, 90, 90), width=3)
    # a fine "sharp detail" target at the center point C6 and at A1
    for cx, cy in ((W // 2, H // 2), (2195, 1816)):
        for r in range(10, 220, 12):
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255), width=2)
    d.text((W // 2 - 300, 200), f"SHOT {n}", fill=(255, 255, 0))
    for i in range(12):  # big label so shots are easy to tell apart when zoomed
        d.rectangle([200 + i * 40, 3800, 220 + i * 40, 3800 + (n % 10) * 60 + 40], fill=(255, 200, 0))
    exif = Image.Exif()
    exif[0x0112] = 6 if portrait else 1
    exif[0x0110] = "NIKON D810"
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85, exif=exif.tobytes())
    return buf.getvalue()


_order = threading.Condition()
_next_announce = [None]  # the camera announces shots in the order they were taken


# --- failure injection (safety-net tests) ---
# FAKE_FAIL_EVERY=N: files of every Nth shot fail their first FAKE_FAIL_TIMES downloads
# FAKE_FAIL_FOREVER=DSC_0102.NEF[,...]: these never download
FAIL_EVERY = int(os.environ.get("FAKE_FAIL_EVERY", "0"))
FAIL_TIMES = int(os.environ.get("FAKE_FAIL_TIMES", "2"))
FAIL_FOREVER = set(filter(None, os.environ.get("FAKE_FAIL_FOREVER", "").split(",")))
_fail_counts = {}


def _maybe_fail(folder, name):
    import re as _re
    flag = os.path.join(CAM_DIR, "fail_forever")  # names listed here fail until the file is removed
    dyn = set()
    if os.path.exists(flag):
        with open(flag) as f:
            dyn = set(f.read().split())
    if name in FAIL_FOREVER or name in dyn:
        _log(f"FAILFOREVER {name}")
        raise GPhoto2Error(GP_ERROR, "Unspecified error")
    if not FAIL_EVERY:
        return
    m = _re.search(r"(\d+)", name)
    if not m or int(m.group(1)) % FAIL_EVERY:
        return
    n = _fail_counts.get((folder, name), 0)
    if n < FAIL_TIMES:
        _fail_counts[(folder, name)] = n + 1
        _log(f"FAIL {name} #{n + 1}")
        raise GPhoto2Error(GP_ERROR, "Unspecified error")


# FAKE_PERSIST=1: the "card" is kept in $FAKE_CAM_DIR/card, so it survives restarts
PERSIST = bool(os.environ.get("FAKE_PERSIST"))


def _persist(folder, name, blob):
    if PERSIST and folder != "/":
        d = os.path.join(CAM_DIR, "card")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "wb") as f:
            f.write(blob)


def _load_card():
    d = os.path.join(CAM_DIR, "card")
    if PERSIST and os.path.isdir(d):
        for nm in os.listdir(d):
            with open(os.path.join(d, nm), "rb") as f:
                _files[("/store_00010001/DCIM/100ND810", nm)] = f.read()


NO_CARD = bool(os.environ.get("FAKE_NO_CARD"))      # no memory card in the camera
RAW_ONLY = bool(os.environ.get("FAKE_RAW_ONLY"))    # camera set to RAW only
_sdram_cnt = [0]
# --- the camera's memory (SAVE TO COMPUTER), modelled on libgphoto2's ptp2
# camlib (library.c, camera_wait_for_event, PTP_EC_Nikon_ObjectAddedInSDRAM):
# Nikon exposes only the image at the FRONT of its memory queue (0xFFFF0001).
# When wait_for_event() reads an "object added in SDRAM" event it DOWNLOADS
# that front image right there (GetObject, which frees it in the camera),
# names it capt%04d.jpg / .nef by its format, and parks the data in the
# filesystem's LRU cache; FILE_ADDED is then returned. file_get() of a capt*
# name is served from that cache. The cache keeps only "cached-images"
# pictures (default 2: before adding, it prunes down to 2), so a file not
# collected before 3 more arrive is evicted -- and a cache miss for "/" fails
# for good ("You need to specify a folder starting with /store_xxxxxxxxx/"):
# the camera no longer has the image. Deleting a capt* file only drops it from
# the cache. A failed GetObject inside wait_for_event returns an error; the
# image stays at the front of the camera's queue and the event is used up.
_sdram_q = []          # [blob] in the camera, oldest first
_mem_cache = {}        # name -> blob (libgphoto2's LRU), insertion order = LRU order
_settings = {}
SDRAM_SLOTS = int(os.environ.get("FAKE_SDRAM_SLOTS", "16"))  # images the buffer holds


def _sdram_room(n_objects):
    """Camera buffer full: the shot waits (the camera slows down; nothing is lost)."""
    waited = 0.0
    while True:
        with _lock:
            if len(_sdram_q) + n_objects <= SDRAM_SLOTS:
                return
        if waited == 0.0:
            _log("BUFFERFULL waiting")
        time.sleep(0.02)
        waited += 0.02


def _new_shot(sdram=None):
    """sdram: True = into the camera's memory, sent to the computer (named
    capt0000.jpg... like libgphoto2 does); None = follow 'recordingmedia'."""
    if sdram is None:
        sdram = _config.get("recordingmedia") == "SDRAM"
    if NO_CARD and not sdram:
        _log("NOCARD shutter refused")  # a real body won't release without a card
        return
    with _lock:
        n = _counter[0]
        _counter[0] += 1
    with _order:
        if _next_announce[0] is None:
            _next_announce[0] = n
    _log(f"FIRE DSC_{n:04d}")
    if _lv["on"]:
        with _lock:
            _lv["on"] = False  # the shot ends this live view session; libgphoto2 restarts it
            _lv["blocked_until"] = time.time() + LV_SHOT_BLOCK_SEC
    if os.environ.get("FAKE_CAPTURE_EVENTS"):
        time.sleep(0.08)
        with _lock:
            _other_events.append((0, 'PTP Property d1a2 changed, "shots remaining"'))
            _other_events.append((GP_EVENT_CAPTURE_COMPLETE, None))
    if WRITE_SEC:
        time.sleep(WRITE_SEC)
    if sdram:
        _sdram_room(1 if RAW_ONLY else 2)
    portrait = (n % 3 == 0)
    jpg = _make_jpeg(n, portrait)
    base = f"DSC_{n:04d}"
    folder = "/store_00010001/DCIM/100ND810"
    # optional camera stall: every Nth shot is announced late, and the shots
    # after it pile up behind it (they're announced in order) -- then all come at once
    if STALL_EVERY and n % STALL_EVERY == 0:
        _log(f"STALL {base}")
        time.sleep(STALL_SEC)
    with _order:
        while _next_announce[0] != n:
            _order.wait()
        _announce(folder, base, jpg, sdram, portrait, n)
        _next_announce[0] = n + 1
        _order.notify_all()


STALL_EVERY = int(os.environ.get("FAKE_STALL_EVERY", "0"))
STALL_SEC = float(os.environ.get("FAKE_STALL_MS", "2500")) / 1000.0
JPEG_PAD = int(float(os.environ.get("FAKE_JPEG_MB", "0")) * 1e6)
NEF_PAD = int(float(os.environ.get("FAKE_NEF_MB", "0")) * 1e6)


def _announce(folder, base, jpg, sdram=False, portrait=False, n=None):
    # optional D810-like file sizes: pad after the JPEG's end marker (decoders
    # ignore it), so piece-wise downloads have realistic piece counts
    import raw_preview  # the app's module: a NEF-shaped TIFF with the JPEG inside
    j = jpg + bytes(max(0, JPEG_PAD - len(jpg)))
    if os.environ.get("FAKE_NEF_FILE"):  # a real NEF from the camera
        if "nef" not in _jpeg_cache:
            with open(os.environ["FAKE_NEF_FILE"], "rb") as f:
                _jpeg_cache["nef"] = f.read()
        nef = _jpeg_cache["nef"]
    else:
        nef = raw_preview.make_test_nef(jpg, orientation=6 if portrait else 1,
                                        raw_padding=max(0, NEF_PAD - len(jpg) - 100))
    if n is not None:  # hidden shot number after the image data (decoders ignore it)
        mark = f"#SHOT{n:05d}#".encode()
        j = j + mark
        nef = nef + mark
    names = []
    with _lock:
        if sdram:
            folder = "/"
            for ext, blob in (("jpg", j), ("nef", nef)):
                if RAW_ONLY and ext == "jpg":
                    continue
                _sdram_q.append(blob)
                names.append(None)  # named when libgphoto2 downloads it
        else:
            if not RAW_ONLY:
                _files[(folder, base + ".JPG")] = j
                names.append(base + ".JPG")
            _files[(folder, base + ".NEF")] = nef  # fake RAW: see run_fake_service
            names.append(base + ".NEF")
        for nm in names:
            _events.append((folder, nm))
            if folder != "/":
                _persist(folder, nm, _files[(folder, nm)])
    _log(f"SHOT {base} -> {folder} {names}")



MEM_FAIL_EVERY = int(os.environ.get("FAKE_MEM_FAIL_EVERY", "0"))


def _download_from_memory():
    """libgphoto2 handling ObjectAddedInSDRAM inside wait_for_event."""
    with _lock:
        blob = _sdram_q[0] if _sdram_q else None
    if blob is None:
        return GP_EVENT_TIMEOUT, None
    kind = "nef" if blob[:2] in (b"II", b"MM") else "jpg"
    probe = f"capt{_sdram_cnt[0]:04d}.{kind}"
    if MEM_FAIL_EVERY and _sdram_cnt[0] % MEM_FAIL_EVERY == MEM_FAIL_EVERY - 1 \
            and _fail_counts.get(("/", _sdram_cnt[0]), 0) < 1:
        _fail_counts[("/", _sdram_cnt[0])] = 1
        _log(f"FAIL memory download (would be {probe}) -- stays in the camera")
        raise GPhoto2Error(-7, "I/O problem")  # event used up, image stays at the front
    if XFER_SEC:
        time.sleep(_xfer_time("x." + kind))
    with _lock:
        _sdram_q.pop(0)  # a complete GetObject frees it in the camera
        name = f"capt{_sdram_cnt[0]:04d}.{kind}"
        _sdram_cnt[0] += 1
        keep = _cached_images()
        while len(_mem_cache) > keep:
            gone = next(iter(_mem_cache))
            del _mem_cache[gone]
            _log(f"EVICT {gone}")
        _mem_cache[name] = blob
    _log(f"MEMDL {name}")
    return GP_EVENT_FILE_ADDED, _FilePath("/", name)


def _cached_images():
    try:
        return max(0, int(_settings.get(("libgphoto", "cached-images"), "2")))
    except ValueError:
        return 2


if os.environ.get("FAKE_HAS_SETTINGS"):  # python-gphoto2 builds that expose gp_setting_*
    def gp_setting_set(ident, key, value):
        _settings[(ident, key)] = value
        _log(f"SETTING {ident}/{key}={value}")
        return GP_OK

    def gp_setting_get(ident, key):
        return _settings.get((ident, key), "")


NO_PARTIAL = bool(os.environ.get("FAKE_NO_PARTIAL"))


def _xfer_time(name):
    # FAKE_XFER_MS = time for one JPEG; a RAW is about 4x as big
    return XFER_SEC * (4 if name.upper().endswith(".NEF") else 1)


class _InfoFile:
    def __init__(self, size):
        self.size = size


class _Info:
    def __init__(self, size):
        self.file = _InfoFile(size)


class _FilePath:
    def __init__(self, folder, name):
        self.folder, self.name = folder, name


_lv = {"on": False, "n": 0, "starts": 0, "blocked_until": 0.0, "tid": 100, "af": (3680, 2456), "focused": False}
LV_WHOLE = (7360, 4912)  # the camera's live view coordinate system (from the frame header)
LV_BOX = (368, 491)
LV_FRAME_SEC = float(os.environ.get("FAKE_LV_FRAME_MS", "25")) / 1000.0
LV_SHOT_BLOCK_SEC = float(os.environ.get("FAKE_LV_SHOT_BLOCK_MS", "400")) / 1000.0
LV_NO_ZOOM = bool(os.environ.get("FAKE_LV_NO_ZOOM"))


def raw_liveview():
    """GetLiveViewImg as the camera answers it: 384-byte header + JPEG."""
    with _lock:
        if not _lv["on"] or time.time() < _lv["blocked_until"]:
            _lv["tid"] += 1
            return 0xA00B, b""
    time.sleep(LV_FRAME_SEC)
    _lv["n"] += 1
    _lv["tid"] += 1
    hdr = bytearray(384)

    def be16(o, v):
        hdr[o] = (v >> 8) & 255
        hdr[o + 1] = v & 255
    be16(8, 640); be16(10, 424); be16(12, LV_WHOLE[0]); be16(14, LV_WHOLE[1])
    be16(24, LV_BOX[0]); be16(26, LV_BOX[1]); be16(28, _lv["af"][0]); be16(30, _lv["af"][1])
    hdr[48] = 2 if _lv["focused"] else 1
    return 0x2001, bytes(hdr) + _lv_jpeg(_lv["n"], _config.get("liveviewimagezoomratio", ""))


def _lv_jpeg(n, zoom):
    """A 640x424 live view frame (the D810's size) with the frame number on it."""
    from PIL import Image, ImageDraw
    import io
    im = Image.new("RGB", (640, 424), (30 + n % 60, 40, 60))
    d = ImageDraw.Draw(im)
    x = (n * 6) % 640
    d.rectangle([x, 150, x + 60, 270], fill=(220, 180, 40))
    d.text((12, 10), f"LIVE {n:05d} {zoom}", fill=(255, 255, 255))
    # a cross where the camera's focus point is (the real camera draws none:
    # this lets a screenshot show whether the app's box lines up with it)
    cx, cy = _lv["af"][0] * 640 // LV_WHOLE[0], _lv["af"][1] * 424 // LV_WHOLE[1]
    d.line([cx - 8, cy, cx + 8, cy], fill=(0, 255, 255), width=2)
    d.line([cx, cy - 8, cx, cy + 8], fill=(0, 255, 255), width=2)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=70)
    return b.getvalue()


class _CamFile:
    def __init__(self, data):
        self._d = data

    def get_data_and_size(self):
        return memoryview(self._d)


class _Abilities:
    model = "Nikon DSC D810"


class _Storage:
    capacitykbytes = 64000000
    freekbytes = int(os.environ.get("FAKE_FREE_KB", "30000000"))
    freeimages = int(os.environ.get("FAKE_FREE_IMAGES", "900"))
    description = "CF card"


class _Widget:
    def __init__(self, name):
        self.name = name

    def get_value(self):
        return _config[self.name]

    def set_value(self, v):
        if self.name == "controlmode" and not isinstance(v, str):
            raise TypeError("want str")
        self._pending = str(v)

    def get_label(self):
        return self.name.title()

    def get_name(self):
        return self.name

    def get_type(self):
        return _TYPES.get(self.name, GP_WIDGET_RADIO)

    def count_children(self):
        return 0

    def get_readonly(self):
        return 1 if self.name in _READONLY else 0

    def count_choices(self):
        return len(self.choices())

    def get_choice(self, i):
        return self.choices()[i]

    def choices(self):
        return {"capturetarget": ["Internal RAM", "Memory card"], "recordingmedia": ["Card", "SDRAM"], "applicationmode": ["Application Mode 0", "Application Mode 1"], "imagereview": ["On", "Off"],
                "iso": ["64", "100", "200"], "f-number": ["f/4", "f/8"],
                "focusmode": ["AF-S", "AF-C", "MF"], "exposurecompensation": ["-2", "-1.666", "-1.333", "-1", "-0.666", "-0.333", "0", "0.333", "0.666", "1", "1.333", "1.666", "2"],
                "flashmode": ["Fill flash", "Red-eye", "Off"],
                "shutterspeed": ["0.0002s", "0.0005s", "0.0010s", "0.0020s", "0.0040s", "0.0080s", "0.0166s",
                                 "0.0333s", "0.0666s", "0.1250s", "0.2500s", "0.5000s", "1.0000s", "Bulb"],
                "liveviewimagezoomratio": ["Entire Display", "Unknown value 0001", "25%", "Unknown value 0003", "50%",
                                           "Unknown value 0005", "100%", "200%"]}.get(self.name, [])

    def get_range(self):
        if self.name == "colortemperature":
            return (2500.0, 10000.0, 10.0)
        raise GPhoto2Error(GP_ERROR)


class _Section:
    def __init__(self, name, label, kids):
        self.name, self.label, self.kids = name, label, kids

    def get_type(self):
        return GP_WIDGET_SECTION

    def get_name(self):
        return self.name

    def get_label(self):
        return self.label

    def count_children(self):
        return len(self.kids)

    def get_child(self, i):
        return _Widget(self.kids[i][0])


class _Root:
    def get_type(self):
        return GP_WIDGET_WINDOW

    def get_name(self):
        return "main"

    def count_children(self):
        return len(_TREE)

    def get_child(self, i):
        n, label, kids = _TREE[i]
        return _Section(n, label, kids)

    def get_child_by_name(self, name):
        if name not in _config:
            raise GPhoto2Error(GP_ERROR, "not found")
        return _Widget(name)


_watch_started = [False]


def _start_shutter_watch():
    """The physical shutter: touching $FAKE_CAM_DIR/shoot fires a shot at that
    moment, whatever the service happens to be doing (like a real camera)."""
    if _watch_started[0]:
        return
    _watch_started[0] = True

    def watch():
        flag = os.path.join(CAM_DIR, "shoot")
        while True:
            if os.path.exists(flag):
                try:
                    os.remove(flag)
                except OSError:
                    pass
                _log("PRESS")
                threading.Thread(target=_new_shot, daemon=True).start()
            time.sleep(0.005)
    threading.Thread(target=watch, daemon=True).start()


class Camera:
    def init(self):
        if not getattr(Camera, "_loaded", False):
            Camera._loaded = True
            _load_card()
        if os.path.exists(os.path.join(CAM_DIR, "unplugged")):
            raise GPhoto2Error(GP_ERROR_MODEL_NOT_FOUND, "Could not find the requested device")
        _log("INIT")

    def exit(self):
        _log("EXIT")

    def get_abilities(self):
        return _Abilities()

    def capture_preview(self):
        """libgphoto2's Nikon live view (library.c camera_capture_preview): if
        live view is off it sets RecordingMedia = SDRAM, starts live view and
        (with controlmode off) switches to PC mode; a shot taken during live
        view interrupts it (busy), after which libgphoto2 restarts it -- and
        sets RecordingMedia = SDRAM again."""
        if os.environ.get("FAKE_LV_REFUSE"):
            time.sleep(0.05)
            raise GPhoto2Error(GP_ERROR, "Unspecified error")
        with _lock:
            if time.time() < _lv["blocked_until"]:
                _log("LV BUSY")
                raise GPhoto2Error(GP_ERROR, "Unspecified error")
            start = not _lv["on"]
            if start:
                _config["recordingmedia"] = "SDRAM"
                _config["controlmode"] = "1"
                _lv["on"] = True
                _lv["starts"] += 1
        if start:
            _log("LV START (recordingmedia=SDRAM, controlmode=1)")
            time.sleep(0.25)
        time.sleep(LV_FRAME_SEC)
        _lv["n"] += 1
        _lv["tid"] += 2  # GetDevicePropValue(LiveViewStatus) + GetLiveViewImg
        return _CamFile(_lv_jpeg(_lv["n"], _config.get("liveviewimagezoomratio", "")))

    def get_single_config(self, name):
        if name not in _config:
            raise GPhoto2Error(GP_ERROR, "not found")
        return _Widget(name)

    def set_single_config(self, name, widget):
        if name == "opcode" and time.time() < _busy_until[0]:
            _log("BUSY")
            raise GPhoto2Error(GP_ERROR_CAMERA_BUSY, "Camera is busy")
        if name == "liveviewimagezoomratio" and LV_NO_ZOOM:
            raise GPhoto2Error(GP_ERROR_NOT_SUPPORTED, "Unsupported")
        _config[name] = getattr(widget, "_pending", _config[name])
        _log(f"SET {name}={_config[name]}")
        if name == "viewfinder" and _config[name] in ("0", "False"):
            _lv["on"] = False  # ptp_nikon_end_liveview
            _log("LV END")
        if name == "autofocusdrive":
            if not _lv["on"]:
                raise GPhoto2Error(GP_ERROR, "Unspecified error")
            time.sleep(0.3)
            _log("AFDRIVE")
            _lv["focused"] = not os.environ.get("FAKE_AF_FAIL")
            if not _lv["focused"]:
                raise GPhoto2Error(GP_ERROR, "Unspecified error")  # OutOfFocus
        if name == "changeafarea":
            if not _lv["on"]:
                raise GPhoto2Error(GP_ERROR, "Unspecified error")  # works only in live view
            x, y = (int(v) for v in _config[name].split("x"))
            _lv["af"] = (x, y)
            _lv["focused"] = False
            _log(f"AFAREA {x}x{y}")
        if name == "opcode" and _config[name].lower().startswith(("0x9207", "0x100e")):
            to_memory = _config[name].lower().replace(" ", "").endswith(",0x1")
            if NO_CARD and not to_memory:
                raise GPhoto2Error(GP_ERROR, "Store not available")  # no card to record to
            _busy_until[0] = time.time() + BUSY_SEC
            threading.Thread(target=_new_shot, args=(to_memory,), daemon=True).start()

    def get_config(self):
        return _Root()

    def set_config(self, cfg):
        _log("SET_CONFIG")

    def get_storageinfo(self):
        return [] if NO_CARD else [_Storage()]

    def file_delete(self, folder, name):
        if folder == "/":
            with _lock:
                _mem_cache.pop(name, None)
            _log(f"DELETE {folder} {name} (dropped from libgphoto2's cache)")
            return
        with _lock:
            _files.pop((folder, name), None)
        _log(f"DELETE {folder} {name}")

    def trigger_capture(self):
        _log("TRIGGER")
        threading.Thread(target=_new_shot, daemon=True).start()

    def wait_for_event(self, timeout_ms):
        if os.environ.get("FAKE_LOG_POLLS"):
            _log("POLL")
        _start_shutter_watch()
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            with _lock:
                if _other_events:
                    return _other_events.pop(0)
                ev = _events.pop(0) if _events else None
            if ev and ev[0] == "/":
                return _download_from_memory()
            if ev:
                _list_cost(ev[0])
                return GP_EVENT_FILE_ADDED, _FilePath(*ev)
            time.sleep(0.02)
        return GP_EVENT_TIMEOUT, None

    def folder_list_folders(self, folder):
        tree = {"/": [] if NO_CARD else ["store_00010001"], "/store_00010001": ["DCIM"],
                "/store_00010001/DCIM": ["100ND810"]}
        if folder not in tree:
            raise GPhoto2Error(GP_ERROR, "no such folder")
        return [(n, None) for n in tree[folder]]

    def folder_list_files(self, folder):
        _list_cost(folder)
        return [(f"OLD_{i:04d}.JPG", None) for i in range(EXISTING if folder == FOLDER else 0)]

    def file_get(self, folder, name, ftype):
        if folder != "/":  # (a cache hit can't fail)
            _maybe_fail(folder, name)
        if folder == "/":  # served from libgphoto2's cache, or gone for good
            with _lock:
                data = _mem_cache.get(name)
            if data is None:
                _log(f"GETMEM {name} MISS (evicted)")
                raise GPhoto2Error(GP_ERROR, "You need to specify a folder starting with /store_xxxxxxxxx/")
            _log(f"GETMEM {name}")
            return _CamFile(data)
        with _lock:
            data = _files.get((folder, name))
        if data is None:
            raise GPhoto2Error(GP_ERROR, "no such file")
        if ftype == GP_FILE_TYPE_PREVIEW:
            raise GPhoto2Error(GP_ERROR, "no preview")
        if XFER_SEC:
            time.sleep(_xfer_time(name))
        _log(f"GET {name}")
        return _CamFile(data)

    def file_get_info(self, folder, name):
        if folder == "/":
            with _lock:
                data = _mem_cache.get(name)
            if data is None:
                raise GPhoto2Error(GP_ERROR, "no such file")
            return _Info(len(data))
        with _lock:
            data = _files.get((folder, name))
        if data is None:
            raise GPhoto2Error(GP_ERROR, "no such file")
        return _Info(len(data))

    def file_read(self, folder, name, ftype, offset, buf):
        """Partial read (PTP GetPartialObject), like python-gphoto2's Camera.file_read."""
        if NO_PARTIAL or folder == "/":
            raise GPhoto2Error(GP_ERROR_NOT_SUPPORTED, "Unsupported operation")
        if offset == 0:
            _maybe_fail(folder, name)
        with _lock:
            data = _files.get((folder, name))
        if data is None:
            raise GPhoto2Error(GP_ERROR, "no such file")
        chunk = data[offset:offset + len(buf)]
        buf[:len(chunk)] = chunk
        if XFER_SEC and data:
            time.sleep(_xfer_time(name) * len(chunk) / len(data))
        _log(f"READ {name} {offset}+{len(chunk)}")
        return len(chunk)
