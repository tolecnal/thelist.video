#!/usr/bin/env python3
"""Draw the clapperboard favicon: favicon.svg, favicon.ico (16, 32) and apple-touch-icon.png.

One set of polygons on a 32x32 grid feeds both the SVG and the Pillow renders, so they match.
Run ``python3 bin/make_favicons.py`` after changing the shapes, and commit the output.
"""

import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / "src" / "thelist" / "static" / "img"
RED = "#d7263d"  # brand-600, oklch(0.56 0.21 20)
DARK = "#1f1f24"
WHITE = "#ffffff"
GRID = 32
SUPERSAMPLE = 8

Point = tuple[float, float]


def _rotate(points: list[Point], centre: Point, degrees: float) -> list[Point]:
    a = math.radians(degrees)
    cx, cy = centre
    return [
        (
            cx + (x - cx) * math.cos(a) - (y - cy) * math.sin(a),
            cy + (x - cx) * math.sin(a) + (y - cy) * math.cos(a),
        )
        for x, y in points
    ]


def _stripes(top: float, bottom: float, x0: float, x1: float) -> list[list[Point]]:
    """Slanted white bars across a band, kept inside x0..x1."""
    bars = []
    x = x0 + 2
    while x + 3 <= x1:
        bars.append(
            [(x, top), (x + 3, top), (x + 1, bottom), (x - 2 if x - 2 >= x0 else x0, bottom)]
        )
        x += 6
    return bars


def shapes() -> list[tuple[str, list[Point], bool]]:
    """(colour, polygon, outline_only) in drawing order."""
    hinge = (4.0, 12.0)
    body = [(4, 14), (28, 14), (28, 28), (4, 28)]
    band = [(4, 14), (28, 14), (28, 18), (4, 18)]
    clapper = [(4, 8), (28, 8), (28, 12), (4, 12)]
    out: list[tuple[str, list[Point], bool]] = [
        (RED, body, False),
        (DARK, band, False),
    ]
    out += [(WHITE, bar, False) for bar in _stripes(14, 18, 4, 28)]
    out.append((DARK, band, True))  # outline drawn over the stripes, so they stay enclosed
    out.append((DARK, _rotate(clapper, hinge, -16), False))
    out += [(WHITE, _rotate(bar, hinge, -16), False) for bar in _stripes(8, 12, 4, 28)]
    out.append((DARK, _rotate(clapper, hinge, -16), True))
    return out


def svg() -> str:
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">',
        "<title>thelist.video</title>",
    ]
    for fill, poly, outlined in shapes():
        pts = " ".join(f"{x:.2f},{y:.2f}" for x, y in poly)
        if outlined:
            parts.append(
                f'<polygon points="{pts}" fill="none" stroke="{fill}" stroke-width="1" '
                'stroke-linejoin="round"/>'
            )
        else:
            parts.append(f'<polygon points="{pts}" fill="{fill}"/>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render(size: int) -> Image.Image:
    big = size * SUPERSAMPLE
    scale = big / GRID
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    for fill, poly, outlined in shapes():
        pts = [(x * scale, y * scale) for x, y in poly]
        if outlined:
            draw.polygon(pts, outline=fill, width=max(1, round(scale)))
        else:
            draw.polygon(pts, fill=fill)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "favicon.svg").write_text(svg())
    render(32).save(OUT / "favicon.ico", sizes=[(16, 16), (32, 32)])
    touch = Image.new("RGBA", (180, 180), WHITE)  # iOS shows transparency as black
    icon = render(152)
    touch.alpha_composite(icon, (14, 14))
    touch.convert("RGB").save(OUT / "apple-touch-icon.png", optimize=True)
    print(f"Wrote favicons to {OUT}")


if __name__ == "__main__":
    main()
