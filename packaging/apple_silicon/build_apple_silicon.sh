#!/bin/bash
# =============================================================================
# Snap for Apple Silicon -- builds on an Apple Silicon Mac with Xcode and the
# internet (e.g. a GitHub Actions macos-15 runner):
#
#   bash packaging/apple_silicon/build_apple_silicon.sh
#
# Makes dist/Snap-<version>-AppleSilicon.dmg (+ .zip, .sha256):
#   - the Swift window compiled for arm64 (macOS 14+)
#   - its own Python 3.12 (python-build-standalone) with the camera library
#     gphoto2, Pillow and websockets (PyPI wheels; gphoto2's Apple Silicon
#     wheels need macOS 14)
#   - the camera engine, exiftool, an arm64 ffmpeg for TimeLapse exports
#   - every program file signed ad hoc (Apple Silicon only runs signed code)
# =============================================================================
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
VERSION="$(cat packaging/native_app/VERSION)"
MIN_MACOS=14.0
PYVER=3.12
WORK="$ROOT/build/as"
DIST="$ROOT/dist"
rm -rf "$WORK" && mkdir -p "$WORK" "$DIST"
say() { echo "== $*"; }
[ "$(uname -m)" = "arm64" ] || { echo "Run this on an Apple Silicon Mac."; exit 1; }

# --- Python ------------------------------------------------------------------
say "Python $PYVER for Apple Silicon"
curl -fsSL "https://api.github.com/repos/astral-sh/python-build-standalone/releases?per_page=8" \
    ${GITHUB_TOKEN:+-H "Authorization: Bearer $GITHUB_TOKEN"} -o "$WORK/releases.json"
URL="$(grep -Eo "https://[^\"]*/cpython-${PYVER//./\\.}\.[0-9]+(%2B|\+)[0-9]+-aarch64-apple-darwin-install_only\.tar\.gz" \
       "$WORK/releases.json" | head -n 1)"
[ -n "$URL" ] || { echo "no Python download found"; exit 1; }
echo "   $URL"
curl -fsSL --retry 3 "$URL" -o "$WORK/python.tar.gz"
curl -fsSL --retry 3 "${URL%/*}/SHA256SUMS" -o "$WORK/SHA256SUMS"
NAME="$(basename "$URL" | sed 's/%2B/+/g')"
WANT="$(grep -F "$NAME" "$WORK/SHA256SUMS" | head -n 1 | awk '{print $1}')"
GOT="$(shasum -a 256 "$WORK/python.tar.gz" | awk '{print $1}')"
[ -n "$WANT" ] && [ "$WANT" = "$GOT" ] || { echo "Python checksum mismatch"; exit 1; }
mkdir -p "$WORK/py" && tar -xzf "$WORK/python.tar.gz" -C "$WORK/py"
PY="$WORK/py/python/bin/python3"

say "camera library (gphoto2), Pillow, websockets"
"$PY" -m pip install --disable-pip-version-check --no-warn-script-location -q \
    --only-binary=:all: "gphoto2>=2.5,<3" pillow "websockets>=13,<16"
rm -rf "$WORK"/py/python/lib/python3.*/site-packages/bin
"$PY" - <<'PYC'
import gphoto2 as gp, PIL, websockets
al = gp.CameraAbilitiesList(); al.load()
models = [al.get_abilities(i).model for i in range(len(al))]
print("   gphoto2", gp.__version__, "| libgphoto2", gp.gp_library_version(gp.GP_VERSION_SHORT)[0],
      "| Pillow", PIL.__version__, "| websockets", websockets.__version__)
print("   cameras known:", len(models), "| D810:", any("D810" in m for m in models),
      "| Z 8:", any("Z 8" in m or "Z8" in m for m in models))
PYC

# --- exiftool, ffmpeg, websockets source (the kit script wants them) ------------
say "exiftool"
git clone -q --depth 1 https://github.com/exiftool/exiftool.git "$WORK/exiftool"
say "ffmpeg for Apple Silicon (imageio-ffmpeg wheel)"
"$PY" -m pip download -q --only-binary=:all: --no-deps --platform macosx_11_0_arm64 imageio-ffmpeg -d "$WORK/ff"
(cd "$WORK/ff" && unzip -q -o ./*.whl)
FF="$(ls "$WORK"/ff/imageio_ffmpeg/binaries/ffmpeg-macos-aarch64* | head -n 1)"
[ -n "$FF" ] || { echo "no arm64 ffmpeg in the wheel"; exit 1; }
chmod +x "$FF"; "$FF" -hide_banner -version | head -n 1
WS_SRC="$(ls -d "$WORK"/py/python/lib/python3.*/site-packages | head -n 1)"

# --- the app (same assembly as the Intel kit) ------------------------------------
say "assembling Snap.app"
PATH="$WORK/py/python/bin:$PATH" EXIFTOOL_SRC="$WORK/exiftool" WEBSOCKETS_SRC="$WS_SRC" \
    FFMPEG_MAC="$FF" FFMPEG_ARCH=arm64 bash packaging/native_app/make_kit.sh "$WORK/kit" >/dev/null
KIT="$(ls -d "$WORK"/kit/Snap-*-Kit | head -n 1)"
STAGE="$WORK/stage"; mkdir -p "$STAGE"
ditto "$KIT/Prebuilt/Snap.app" "$STAGE/Snap.app"
APP="$STAGE/Snap.app"; RES="$APP/Contents/Resources"
/usr/libexec/PlistBuddy -c "Set :LSMinimumSystemVersion $MIN_MACOS" "$APP/Contents/Info.plist"
rm -rf "$RES/app/vendor"                       # websockets is in the app's own Python
ditto "$WORK/py/python" "$RES/python"

say "compiling the window for arm64 ($(xcrun swiftc --version 2>&1 | head -n 1))"
SDK="$(xcrun --sdk macosx --show-sdk-path)"
compiled=""
for mode in 4 4.2 5; do
    if xcrun -sdk macosx swiftc -swift-version "$mode" -O -whole-module-optimization \
            -target "arm64-apple-macos$MIN_MACOS" -sdk "$SDK" \
            packaging/native_app/Sources/*.swift -o "$APP/Contents/MacOS/Snap" 2> "$WORK/swift-$mode.log"; then
        compiled="$mode"; break
    fi
    echo "   Swift language mode $mode didn't compile:"; grep -E "error:" "$WORK/swift-$mode.log" | head -n 20 || true
done
[ -n "$compiled" ] || exit 1
echo "   compiled (Swift language mode $compiled)"
grep -c "warning:" "$WORK/swift-$compiled.log" | sed 's/^/   warnings: /' || true

say "signing every program file (ad hoc)"
find "$APP" -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
xattr -cr "$APP"
n=0
while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q "Mach-O"; then codesign -f -s - "$f" >/dev/null && n=$((n + 1)); fi
done < <(find "$RES" -type f \( -perm -u+x -o -name '*.so' -o -name '*.dylib' \) -print0)
echo "   $n program files"
codesign -f -s - "$APP"
codesign --verify --deep --strict "$APP" && echo "   Snap.app signature OK"
python3 "$ROOT/packaging/apple_silicon/macho_check.py" "$APP" 14

say "disk image"
cp "$KIT/Prebuilt/READ ME FIRST.txt" "$STAGE/READ ME FIRST.txt"
sed -i '' -e "1s/.*/Snap $VERSION -- for Apple Silicon Macs (macOS 14 or newer)/" "$STAGE/READ ME FIRST.txt"
ln -s /Applications "$STAGE/Applications"
DMG="$DIST/Snap-$VERSION-AppleSilicon.dmg"
rm -f "$DMG"
hdiutil create -volname "Snap $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
hdiutil verify "$DMG" >/dev/null
(cd "$DIST" && shasum -a 256 "$(basename "$DMG")" > "$(basename "$DMG").sha256" \
    && rm -f "$(basename "$DMG" .dmg).zip" && zip -q -0 -X "$(basename "$DMG" .dmg).zip" "$(basename "$DMG")")
echo "$APP" > "$WORK/app_path"
say "DONE: $(basename "$DMG") ($(du -h "$DMG" | cut -f1 | tr -d ' '))"
