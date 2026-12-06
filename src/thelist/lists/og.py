"""Link-preview (Open Graph) images for lists (spec §15).

1200x630 JPEG: the list title on the left, a fan of the first posters on the right,
and small site branding. Named by a content hash so a change makes a new URL.
"""

import contextlib
import hashlib
import io
from functools import cache
from pathlib import Path

from django.core.files.storage import default_storage
from PIL import Image, ImageDraw, ImageFont

from thelist.lists import access
from thelist.lists.models import ListItem, MovieList

OG_ITEMS = 4
SIZE = (1200, 630)
BACKGROUND = (9, 9, 11)  # zinc-950
PLACEHOLDER = (39, 39, 42)  # zinc-800
TEXT = (244, 244, 245)  # zinc-100
MUTED = (161, 161, 170)  # zinc-400
BRAND = (237, 62, 81)  # brand-500
MARGIN = 60
TITLE_WIDTH = 500
POSTER_H = 450
POSTER_W = 300
POSTERS_LEFT = 600
POSTERS_RIGHT = SIZE[0] - MARGIN

Font = ImageFont.FreeTypeFont | ImageFont.ImageFont


# Noto Sans covers Latin (incl. æ ø å), Greek and Cyrillic. CJK titles still show boxes.
FONT = Path(__file__).parent / "fonts" / "NotoSans-Regular.ttf"


@cache
def title_font() -> Font:
    return ImageFont.truetype(FONT, 64)


@cache
def brand_font() -> Font:
    return ImageFont.truetype(FONT, 28)


def _poster_name(item: ListItem) -> str:
    poster = item.display_poster
    if poster is None or poster.status != "ready":
        return "-"
    return str((poster.files.get("jpg") or {}).get("342") or "-")


def _first_items(lst: MovieList) -> list[ListItem]:
    if lst.pk is None:
        return []
    return list(access.visible_items(lst)[:OG_ITEMS])


def og_hash(lst: MovieList) -> str:
    """Changes when anything shown in the preview changes, and only then."""
    parts = ["v1", lst.title]
    for item in _first_items(lst):
        parts += [str(item.movie.tmdb_id), _poster_name(item)]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def _fit(text: str, font: Font, width: int) -> int:
    """How many leading characters of ``text`` fit in ``width`` (at least one)."""
    n = len(text)
    while n > 1 and font.getlength(text[:n]) > width:
        n -= 1
    return n


def wrap(text: str, font: Font, width: int, max_lines: int = 3) -> list[str]:
    """Greedy word wrap; words wider than a line are broken; the last line gets an ellipsis."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if font.getlength(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        while font.getlength(word) > width:
            n = _fit(word, font, width)
            lines.append(word[:n])
            word = word[n:]
        current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and font.getlength(last + "…") > width:
            last = last[:-1].rstrip()
        lines = [*lines[: max_lines - 1], last + "…"]
    return lines


def _poster_image(item: ListItem) -> Image.Image | None:
    name = _poster_name(item)
    if name == "-":
        return None
    with contextlib.suppress(Exception), default_storage.open(name) as f:
        img = Image.open(f)
        img.load()
        return img.convert("RGB").resize((POSTER_W, POSTER_H), Image.Resampling.LANCZOS)
    return None


def render_og(lst: MovieList) -> bytes:
    img = Image.new("RGB", SIZE, BACKGROUND)
    draw = ImageDraw.Draw(img)

    items = _first_items(lst)
    slots = max(len(items), 1)
    step = (POSTERS_RIGHT - POSTERS_LEFT - POSTER_W) // max(slots - 1, 1)
    top = (SIZE[1] - POSTER_H) // 2
    # Draw back to front so the first poster sits on top, at the left of the fan.
    for i in reversed(range(len(items))):
        x = POSTERS_LEFT + i * step if slots > 1 else POSTERS_RIGHT - POSTER_W
        poster = _poster_image(items[i])
        if poster is None:
            draw.rectangle((x, top, x + POSTER_W, top + POSTER_H), fill=PLACEHOLDER)
        else:
            img.paste(poster, (x, top))

    font = title_font()
    y = 80
    for line in wrap(lst.title, font, TITLE_WIDTH):
        draw.text((MARGIN, y), line, font=font, fill=TEXT)
        y += 76

    small = brand_font()
    base_y = SIZE[1] - MARGIN - 28
    draw.text((MARGIN, base_y), "thelist", font=small, fill=MUTED)
    draw.text((MARGIN + small.getlength("thelist"), base_y), ".movie", font=small, fill=BRAND)

    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue()
