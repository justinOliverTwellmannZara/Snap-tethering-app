"""Sample shots for the Android emulator test: <dir>/images/DSC_0001-3.JPG (already
on the stand-in device), <dir>/samples/sample.jpg (new shots) and
<dir>/samples/portrait.jpg (stored sideways with EXIF orientation 6, as a camera
does for a vertical shot). 4000 x 2667 with fine detail, so 100% means something.
Usage: python3 make_android_samples.py <dir>"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

root = Path(sys.argv[1])
(root / "images").mkdir(parents=True, exist_ok=True)
(root / "samples").mkdir(parents=True, exist_ok=True)
W, H = 4000, 2667


def font(size):
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default()


def picture(w, h, label, hue):
    xs = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    ys = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    r = (40 + 120 * xs + hue) % 256 + 0 * ys
    g = 50 + 100 * ys + 0 * xs
    b = np.full((h, w), (160 + hue // 2) % 256, np.float32)
    im = Image.fromarray(np.stack([r, g, b], -1).astype(np.uint8), "RGB")
    d = ImageDraw.Draw(im)
    for x in range(0, w, 100):                    # a grid every 100 px
        d.line([(x, 0), (x, h)], fill=(255, 255, 255), width=1)
    for y in range(0, h, 100):
        d.line([(0, y), (w, y)], fill=(255, 255, 255), width=1)
    small = font(18)
    for y in range(50, h, 200):                   # fine print: only readable at 100%
        for x in range(50, w, 400):
            d.text((x, y), f"{x},{y} sharp?", fill=(255, 255, 0), font=small)
    big = font(int(min(w, h) / 7))
    d.text((w * 0.08, h * 0.35), label, fill=(255, 255, 255), font=big, stroke_width=6, stroke_fill=(0, 0, 0))
    return im


exif = Image.Exif()
exif[0x010F] = "NIKON CORPORATION"
exif[0x0110] = "NIKON D810"
for i in (1, 2, 3):
    picture(W, H, f"EARLIER {i}", i * 40).save(root / "images" / f"DSC_{i:04d}.JPG", "JPEG", quality=88, exif=exif)
picture(W, H, "NEW SHOT", 150).save(root / "samples" / "sample.jpg", "JPEG", quality=88, exif=exif)
# a vertical shot: drawn upright, stored turned 90 degrees anticlockwise, tagged "turn 90 clockwise to show"
upright = picture(H, W, "PORTRAIT ↑", 200)
stored = upright.transpose(Image.Transpose.ROTATE_90)
exif6 = Image.Exif()
exif6.update(exif)
exif6[0x0112] = 6
stored.save(root / "samples" / "portrait.jpg", "JPEG", quality=88, exif=exif6)
print("samples in", root)
