"""Draws the app icon (icon.ico + icon-256.png): the shutter from the interface, dark on an olive tile."""
import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
TILE, DARK, WARM = "#c3dc6a", "#232c05", "#ef9a6a"  # same as --accent, --on-accent and --second in app.css
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def draw(size: int) -> Image.Image:
    n = size * 8  # drawn large and reduced, so the edges are smooth
    k = n / 64
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, n - 1, n - 1], radius=15 * k, fill=TILE)
    small = size < 32  # tiny icons: a larger shutter with fewer details
    r = (23 if small else 20) * k
    c = n / 2
    d.ellipse([c - r, c - r, c + r, c + r], fill=DARK)

    def turn(x, y, a):
        s = r / (20 * k)
        x, y, t = (x - 32) * k * s, (y - 32) * k * s, math.radians(a)
        return c + x * math.cos(t) - y * math.sin(t), c + x * math.sin(t) + y * math.cos(t)
    for a in range(0, 360, 60):  # a blade edge runs from a corner of the opening out to the rim
        d.line([turn(32, 22.5, a), turn(44.24, 15.43, a)], fill=TILE, width=round((3.6 if small else 3) * k))
    d.polygon([turn(32, 22.5, a) for a in range(0, 360, 60)], fill=WARM)
    return img.resize((size, size), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    pics = [draw(s) for s in SIZES]
    pics[-1].save(ROOT / "icon.ico", sizes=[(s, s) for s in SIZES], append_images=pics[:-1])
    pics[-1].save(ROOT / "icon-256.png")
