# Snap

A tethered-shooting app for Nikon cameras on macOS: a native window (Swift /
AppKit) over a Python camera engine (libgphoto2 through python-gphoto2).

- Shoot from the computer or the camera; shots arrive full size with a
  preview, focus check, RAW view, star ratings (XMP and/or embedded), live
  view, bracketing, a reference view and an overlay.
- **TimeLapse Mode**: intervals, schedules and shooting hours, review and
  export to ProRes / H.265 / H.264 / JPEG sequence (ffmpeg).
- **Wireless Mode**: receives shots from a Wi-Fi tethering device
  (TetherGallery or InstaTether pages) as if the camera were on a cable.

## Snap for Android

`android/` is Snap's Wireless Mode for Android tablets (Android 10 and newer):
receives shots from a TetherGallery device, saves them to Pictures/Snap/<session>,
stars written into each JPEG (XMP), a 100% focus check, a collapsible Wireless
pane and big touch controls. Every push that changes it runs the unit tests and
the whole tablet flow on Android 11 and 14 emulators against the stand-in device
(`.github/workflows/android.yml`).

## Layout

- `native_service/` the camera engine (Python 3.9+)
- `browser_ui/` a backup browser window for the engine
- `packaging/native_app/` the Swift window (`Sources/`) and `make_kit.sh`,
  which assembles everything else that goes into Snap.app
- `packaging/apple_silicon/` the Apple Silicon build (macOS 14+), run by
  `.github/workflows/apple-silicon.yml` on a GitHub Apple Silicon Mac
- `packaging/tests/` engine tests against a fake camera and fake devices

## Apple Silicon build

Every push to `main` builds `Snap-<version>-AppleSilicon.dmg`, runs the
engine tests and a launch check with screenshots, and publishes the zipped
disk image as a pre-release. The app is signed ad hoc: the first time, open
it with System Settings > Privacy & Security > Open Anyway.
