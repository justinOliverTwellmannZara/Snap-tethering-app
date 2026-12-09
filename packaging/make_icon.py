"""Draws CameraTether's app icon (an aperture on a dark tile with a small red
'tethered' dot) and writes a macOS .iconset folder for `iconutil`.

Usage: python3 make_icon.py <output.iconset>
"""
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024


def draw_master():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad, radius = 90, 190
    # soft shadow under the tile
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((pad, pad + 18, S - pad, S - pad + 18), radius, fill=(0, 0, 0, 110))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(22)))
    d.rounded_rectangle((pad, pad, S - pad, S - pad), radius, fill=(28, 31, 36, 255))

    cx = cy = S // 2
    ring_r, inner_r = 300, 250
    d.ellipse((cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r), fill=(62, 68, 78, 255))
    d.ellipse((cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r), fill=(14, 16, 19, 255))

    # six aperture blades around a hexagonal opening
    blades = 6
    open_r = 95
    colors = [(210, 214, 220, 255), (182, 187, 195, 255)]
    for i in range(blades):
        a0 = math.radians(i * 360 / blades)
        a1 = math.radians((i + 1) * 360 / blades)
        p_open0 = (cx + open_r * math.cos(a0), cy + open_r * math.sin(a0))
        p_open1 = (cx + open_r * math.cos(a1), cy + open_r * math.sin(a1))
        p_edge1 = (cx + (inner_r - 6) * math.cos(a1 + 0.35), cy + (inner_r - 6) * math.sin(a1 + 0.35))
        p_edge0 = (cx + (inner_r - 6) * math.cos(a0 + 0.35), cy + (inner_r - 6) * math.sin(a0 + 0.35))
        d.polygon([p_open0, p_open1, p_edge1, p_edge0], fill=colors[i % 2])
    # keep blades inside the lens
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse((cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r), fill=255)
    lens = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    lens.paste(img, (0, 0), mask)
    base = img.copy()
    ImageDraw.Draw(base).ellipse((cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r), fill=(14, 16, 19, 255))
    base.alpha_composite(lens)

    # red "live" dot, top right
    dd = ImageDraw.Draw(base)
    r = 58
    x, y = S - pad - 150, pad + 150
    dd.ellipse((x - r - 10, y - r - 10, x + r + 10, y + r + 10), fill=(28, 31, 36, 255))
    dd.ellipse((x - r, y - r, x + r, y + r), fill=(232, 64, 58, 255))
    return base


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    master = draw_master()
    for size in (16, 32, 128, 256, 512):
        master.resize((size, size), Image.LANCZOS).save(out / f"icon_{size}x{size}.png")
        master.resize((size * 2, size * 2), Image.LANCZOS).save(out / f"icon_{size}x{size}@2x.png")


if __name__ == "__main__":
    main()
