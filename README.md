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

`android/` is Snap for Android tablets (Android 10 and newer), with big touch
controls:

- **Camera on a cable** (USB-C, USB host): Nikon bodies over PTP, written for the
  D810 and Z8. Shoot from the tablet, the camera or the tablet's volume buttons;
  SAVE TO card / both / tablet (straight from the camera's memory, no card);
  RAW-only shots shown from the JPEG inside the NEF; RAWs copied once shooting
  pauses; COPY RATED RAWS; stars written into the JPEG and the NEF (XMP); the
  main camera settings on the pane and every other one under All camera settings.
- **Wireless Mode**: receives shots from a TetherGallery device.

Shots go to Pictures/Snap/<session>. Every push that changes it runs the unit
tests (against a simulated D810 / Z8) and the whole tablet flow on Android 11
and 14 emulators (`.github/workflows/android.yml`).

The camera settings table (`android/app/src/main/assets/nikon_settings.json`,
made by `android/tools/gen_nikon_settings.py`) is derived from
[libgphoto2](https://github.com/gphoto/libgphoto2)'s `camlibs/ptp2/config.c` and
`ptp.h` (LGPL-2.1-or-later); the PTP codes and Nikon behaviour follow it too.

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
