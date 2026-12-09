#!/bin/bash
# =============================================================================
# Assembles Snap.app minus the compiled window (runs on Linux or macOS):
#   Prebuilt/Snap.app   camera engine (native_service), browser_ui (backup
#                       window), websockets, exiftool, ffmpeg, run_service.sh,
#                       icon, Info.plist
#   Sources/*.swift     the window, compiled by the platform's build script
#
#   EXIFTOOL_SRC=/path/to/exiftool  WEBSOCKETS_SRC=/path/to/websockets/src \
#   FFMPEG_MAC=/path/to/ffmpeg [FFMPEG_ARCH=arm64] \
#   packaging/native_app/make_kit.sh [out dir]
# =============================================================================
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
VERSION="${APP_VERSION:-$(cat "$HERE/VERSION")}"
ENGINE_VERSION="$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$ROOT/native_service/config.py")"
OUTDIR="${1:-$ROOT/dist}"
: "${EXIFTOOL_SRC:?set EXIFTOOL_SRC to an exiftool checkout}"
: "${WEBSOCKETS_SRC:?set WEBSOCKETS_SRC to python-websockets/src}"
: "${FFMPEG_MAC:?set FFMPEG_MAC to a macOS ffmpeg binary (x86_64, or arm64 with FFMPEG_ARCH=arm64)}"

KIT="$OUTDIR/Snap-$VERSION-${KIT_LABEL:+$KIT_LABEL-}Kit"
APP="$KIT/Prebuilt/Snap.app"
RES="$APP/Contents/Resources"
rm -rf "$KIT"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Frameworks" "$RES/app/vendor"

echo "== sources + build script"
cp -R "$HERE/Sources" "$KIT/Sources"
[ -f "$HERE/build.sh" ] && cp "$HERE/build.sh" "$KIT/build.sh"
[ -f "$HERE/READ_ME_FIRST_KIT.txt" ] && sed -e "s/__VERSION__/$VERSION/g" -e "s/__ENGINE__/$ENGINE_VERSION/g" "$HERE/READ_ME_FIRST_KIT.txt" > "$KIT/READ ME FIRST.txt"
sed -e "s/__VERSION__/$VERSION/g" -e "s/__ENGINE__/$ENGINE_VERSION/g" "$HERE/WHAT_TO_TEST.txt" > "$KIT/WHAT TO TEST.txt"

echo "== camera engine $ENGINE_VERSION (+ TimeLapse and Wireless Modes) + browser window backup"
cp -R "$ROOT/native_service" "$ROOT/browser_ui" "$RES/app/"
cp -R "$WEBSOCKETS_SRC/websockets" "$RES/app/vendor/"
find "$RES/app" \( -name '__pycache__' -o -name '.DS_Store' -o -name '*.pyc' -o -name '*.so' -o -name 'speedups.c' \) \
     -prune -exec rm -rf {} +
cp "$ROOT/packaging/mac_launcher/run_service.sh" "$RES/run_service.sh"

echo "== exiftool $(grep -m1 "VERSION = " "$EXIFTOOL_SRC/lib/Image/ExifTool.pm" | tr -dc '0-9.')"
mkdir -p "$RES/exiftool"
cp "$EXIFTOOL_SRC/exiftool" "$RES/exiftool/exiftool"
cp -R "$EXIFTOOL_SRC/lib" "$RES/exiftool/lib"

echo "== ffmpeg (video encoder for TimeLapse exports)"
mkdir -p "$RES/ffmpeg"
cp "$FFMPEG_MAC" "$RES/ffmpeg/ffmpeg"
python3 - "$RES/ffmpeg/ffmpeg" "${FFMPEG_ARCH:-x86_64}" <<'PY'
import struct, sys
d = open(sys.argv[1], "rb").read(4096)
want = 0x0100000C if len(sys.argv) > 2 and sys.argv[2] == "arm64" else 0x01000007
assert struct.unpack_from("<I", d, 0)[0] == 0xFEEDFACF and struct.unpack_from("<I", d, 4)[0] == want, \
    "FFMPEG_MAC is not a macOS program for this build's processor (FFMPEG_ARCH)"
PY
cat > "$RES/ffmpeg/ABOUT.txt" <<TXT
ffmpeg 7.1 (static macOS build, from the imageio-ffmpeg package), GPL.
Used only by TimeLapse Mode to make ProRes / H.264 / H.265 videos. Needs macOS 11 or newer
(on older Macs TimeLapse Mode still exports numbered JPEG sequences).
Source code: https://ffmpeg.org
TXT

echo "== icon"
TMP="$(mktemp -d)"
python3 "$ROOT/packaging/make_icon.py" "$TMP/icon.iconset" >/dev/null
python3 -c "from PIL import Image; Image.open('$TMP/icon.iconset/icon_512x512@2x.png').save('$RES/Snap.icns')"
rm -rf "$TMP"

echo "== Info.plist"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>Snap</string>
    <key>CFBundleDisplayName</key><string>Snap</string>
    <key>CFBundleIdentifier</key><string>app.snap.tether</string>
    <key>CFBundleExecutable</key><string>Snap</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleSignature</key><string>????</string>
    <key>CFBundleShortVersionString</key><string>$VERSION</string>
    <key>CFBundleVersion</key><string>$VERSION</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>CFBundleIconFile</key><string>Snap</string>
    <key>CFBundleDevelopmentRegion</key><string>en</string>
    <key>LSMinimumSystemVersion</key><string>10.13</string>
    <key>LSApplicationCategoryType</key><string>public.app-category.photography</string>
    <key>NSPrincipalClass</key><string>NSApplication</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSSupportsAutomaticGraphicsSwitching</key><true/>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsLocalNetworking</key><true/>
        <key>NSAllowsArbitraryLoads</key><true/>
    </dict>
    <key>NSDesktopFolderUsageDescription</key><string>Snap saves each shooting session into a folder on your Desktop.</string>
    <key>NSDocumentsFolderUsageDescription</key><string>Snap can save shooting sessions into your Documents folder.</string>
    <key>NSLocalNetworkUsageDescription</key><string>Snap's Wireless Mode receives the shots from your InstaTether device over Wi-Fi.</string>
    <key>NSRemovableVolumesUsageDescription</key><string>Snap can save shooting sessions onto external drives.</string>
    <key>NSHumanReadableCopyright</key><string>Snap. Native window $VERSION, camera engine $ENGINE_VERSION. Includes exiftool (Phil Harvey, Perl/GPL), websockets (BSD), ffmpeg 7.1 (GPL), Nikon AF point maps from the Focus Points plugin (Apache 2.0).</string>
</dict>
</plist>
PLIST
printf 'APPL????' > "$APP/Contents/PkgInfo"
python3 -c "import plistlib; plistlib.load(open('$APP/Contents/Info.plist','rb'))"

echo "== disk image extras"
sed -e "s/__VERSION__/$VERSION/g" -e "s/__ENGINE__/$ENGINE_VERSION/g" "$HERE/READ_ME_FIRST_DMG.txt" > "$KIT/Prebuilt/READ ME FIRST.txt"
cp "$ROOT/packaging/mac_launcher/terminal_fallback.command" "$KIT/Prebuilt/Start Snap in Terminal (backup).command"

# permissions: readable by all, folders + programs executable
chmod -R u+rw,go+r "$KIT"
find "$KIT" -type d -exec chmod 755 {} +
[ -f "$KIT/build.sh" ] && chmod 755 "$KIT/build.sh"
chmod 755 "$RES/run_service.sh" "$RES/exiftool/exiftool" "$RES/ffmpeg/ffmpeg" \
          "$KIT/Prebuilt/Start Snap in Terminal (backup).command"

echo "== zip"
ZIP="$KIT.zip"
rm -f "$ZIP"
python3 - "$KIT" "$ZIP" <<'PY'
# zip with Unix permissions kept (Archive Utility on the Mac restores them)
import os, stat, sys, zipfile
src, out = sys.argv[1], sys.argv[2]
base = os.path.dirname(src)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for dp, dns, fns in os.walk(src):
        dns.sort(); fns.sort()
        for d in dns:
            p = os.path.join(dp, d)
            zi = zipfile.ZipInfo(os.path.relpath(p, base) + "/", date_time=__import__("time").localtime(os.path.getmtime(p))[:6])
            zi.external_attr = (stat.S_IFDIR | 0o755) << 16 | 0x10
            z.writestr(zi, b"")
        for f in fns:
            p = os.path.join(dp, f)
            zi = zipfile.ZipInfo.from_file(p, os.path.relpath(p, base))
            zi.compress_type = zipfile.ZIP_DEFLATED
            with open(p, "rb") as fh:
                z.writestr(zi, fh.read())
PY
echo "== built $ZIP ($(du -h "$ZIP" | cut -f1))"
