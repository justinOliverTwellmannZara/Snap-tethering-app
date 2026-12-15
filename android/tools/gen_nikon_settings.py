"""Builds android/app/src/main/assets/nikon_settings.json from libgphoto2's PTP
driver (camlibs/ptp2/config.c + ptp.h): every Nikon / generic PTP camera
setting with its label, property code, data type, value format and value table,
and the per-model menus (which table a D810, Z8 ... uses), in libgphoto2's order.

The labels and tables come from libgphoto2 (LGPL-2.1-or-later,
https://github.com/gphoto/libgphoto2), the same library Snap for Mac uses.

Usage: python3 gen_nikon_settings.py <libgphoto2 source dir> <out.json>
"""
import json
import re
import sys
from pathlib import Path

src_dir = Path(sys.argv[1]) / "camlibs" / "ptp2"
out = Path(sys.argv[2])
cfg = (src_dir / "config.c").read_text(encoding="latin-1")
hdr = (src_dir / "ptp.h").read_text(encoding="latin-1")

# ---- constants from ptp.h -----------------------------------------------------
consts = {}
for name, val in re.findall(r"#define\s+(PTP_[A-Z0-9_a-z]+)\s+((?:0x)?[0-9A-Fa-f]+)\b", hdr):
    try:
        consts[name] = int(val, 0)
    except ValueError:
        pass


def const(tok):
    tok = tok.strip()
    if tok in consts:
        return consts[tok]
    try:
        return int(tok, 0)
    except ValueError:
        return None


NIKON = consts["PTP_VENDOR_NIKON"]
DTYPES = {consts[k]: k[8:].lower() for k in consts if k.startswith("PTP_DTC_") and k[8:] in (
    "INT8", "UINT8", "INT16", "UINT16", "INT32", "UINT32", "INT64", "UINT64", "STR")}

# ---- value tables ---------------------------------------------------------------
# static struct deviceproptableu16 name[] = { { N_("label"), 0x0001, 0 }, ... };
tables = {}
for bits, tname, body in re.findall(
        r"static\s+struct\s+deviceproptable(u8|i8|u16|i16|u32)\s+(\w+)\s*\[\]\s*=\s*\{(.*?)\n\};", cfg, re.S):
    rows = []
    for label, value, vendor in re.findall(
            r"\{\s*N_\(\"((?:[^\"\\]|\\.)*)\"\)\s*,\s*(-?(?:0x)?[0-9A-Fa-f]+)\s*,\s*([A-Za-z0-9_x]+)\s*\}", body):
        v = const(vendor)
        if v not in (0, NIKON):
            continue
        rows.append([int(value, 0), label.replace('\\"', '"'), 1 if v == NIKON else 0])
    tables[tname] = {"bits": bits, "rows": rows}

# GENERIC16TABLE(Nikon_FocusMode, nikon_focusmode) -> getter name -> table
getter_table = {}
for kind, name, tbl in re.findall(r"GENERIC(I?\d+)TABLE\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)", cfg):
    getter_table["_get_" + name] = tbl

SPECIAL = {
    "_get_Nikon_OnOff_UINT8": "onoff8", "_get_Nikon_OffOn_UINT8": "offon8", "_get_INT": "int",
    "_get_STR": "str", "_get_Nikon_UWBBias": "range", "_get_Nikon_WBBias": "range",
    "_get_Range_INT8": "range", "_get_Range_UINT8": "range", "_get_FNumber": "fnumber",
    "_get_ExpTime": "exptime", "_get_Nikon_ShutterSpeed": "nikonshutter", "_get_ExpCompensation": "expcomp",
    "_get_Nikon_FlashExposureCompensation": "flashcomp", "_get_BatteryLevel": "battery",
    "_get_Milliseconds": "milliseconds", "_get_STR_ENUMList": "strenum", "_get_Nikon_FocalLength": "focallength",
    "_get_FocalLength": "focallength", "_get_Nikon_WBBiasPresetVal": "int",
    "_get_Nikon_LiveViewProhibitCondition": "hex", "_get_Nikon_MovieProhibitCondition": "hex",
    "_get_Nikon_LightMeter": "int", "_get_Nikon_AngleLevel": "int", "_get_Nikon_LowLight": "int",
    "_get_Nikon_FlashReady": "onoff8", "_get_FocusDistance": "int", "_get_Nikon_HueAdjustment": "range",
    "_get_Sharpness": "range", "_get_Nikon_ApertureAtFocalLength": "int",
}

# ---- submenus: entries in libgphoto2 order -----------------------------------------
ENTRY = re.compile(r"\{\s*N_\(\"((?:[^\"\\]|\\.)*)\"\)\s*,\s*\"([^\"]+)\"\s*,\s*([A-Za-z0-9_x]+)\s*,\s*"
                   r"([A-Za-z0-9_x]+)\s*,\s*([A-Za-z0-9_x]+)\s*,\s*(_get_\w+)\s*,\s*(_put_\w+)\s*\}")
submenus = {}
for sname, body in re.findall(r"static\s+struct\s+submenu\s+(\w+)\s*\[\]\s*=\s*\{(.*?)\n\};", cfg, re.S):
    entries = []
    skipped = 0
    for label, name, code_tok, vendor_tok, dtype_tok, getter, putter in ENTRY.findall(body):
        vendor = const(vendor_tok)
        code = const(code_tok)
        if vendor not in (0, NIKON) or not code_tok.startswith("PTP_DPC") or code is None:
            continue                      # other brands, and actions (opcodes) handled by Snap itself
        if getter in getter_table and getter_table[getter] in tables:
            kind, table = "table", getter_table[getter]
        elif getter in SPECIAL:
            kind, table = SPECIAL[getter], None
        else:
            skipped += 1
            continue
        e = {"label": label, "name": name, "code": code, "dtype": DTYPES.get(const(dtype_tok), "any"),
             "kind": kind, "nikon": vendor == NIKON, "readonly": putter == "_put_None"}
        if table:
            e["table"] = table
        entries.append(e)
    submenus[sname] = entries

# ---- menus: section, model (USB product id) -> submenu, in order --------------------
menus = []
mbody = re.search(r"static\s+struct\s+menu\s+menus\s*\[\]\s*=\s*\{(.*?)\n\};", cfg, re.S).group(1)
for label, name, usbvendor, usbproduct, sub in re.findall(
        r"\{\s*N_\(\"([^\"]+)\"\)\s*,\s*\"(\w+)\"\s*,\s*(0x[0-9a-fA-F]+|0)\s*,\s*(0x[0-9a-fA-F]+|0)\s*,\s*(\w+)\s*,", mbody):
    if sub == "NULL" or sub not in submenus:
        continue
    uv = int(usbvendor, 0)
    if uv not in (0, 0x04B0):
        continue
    menus.append({"section": name, "label": label, "product": int(usbproduct, 0), "vendorOnly": uv == 0x04B0,
                  "entries": submenus[sub]})

used = {e["table"] for m in menus for e in m["entries"] if "table" in e}
data = {
    "source": "libgphoto2 2.5.34 camlibs/ptp2/config.c (LGPL-2.1-or-later), https://github.com/gphoto/libgphoto2",
    "nikonVendor": NIKON,
    "menus": menus,
    "tables": {k: v for k, v in tables.items() if k in used},
}
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
n = sum(len(m["entries"]) for m in menus)
print(f"{len(menus)} menus, {n} settings, {len(data['tables'])} tables -> {out} ({out.stat().st_size // 1024} KB)")
