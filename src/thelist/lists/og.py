"""Link-preview (Open Graph) and dynamic share-grid images for lists (spec §15).

Supports:
- Landscape (1200x630) and vertical Stories (1080x1920) formats
- Classic 4-poster fan or any grid from 1x1 up to 6x6
- Optional custom subset/order of movie TMDB IDs
- Optional rank number badges (#1, #2, ...) and show/hide title overlay
- Per-list accent colors
"""

import contextlib
import hashlib
import io
import re
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Any

from django.core.files.storage import default_storage
from django.utils.translation import gettext_lazy as _
from PIL import Image, ImageDraw, ImageFont

from thelist.core.params import parse_id
from thelist.lists import access
from thelist.lists.models import ListItem, MovieList

OG_ITEMS = 4
MIN_GRID_DIM = 1
MAX_GRID_DIM = 6
MAX_GRID_SLOTS = MAX_GRID_DIM * MAX_GRID_DIM  # 36
_GRID_RE = re.compile(r"^([1-6])x([1-6])$")

SIZE = (1200, 630)
STORY_SIZE = (1080, 1920)
VALID_RATIOS = frozenset({"landscape", "story"})
BACKGROUND = (9, 9, 11)  # zinc-950
STAGE_BG = (16, 16, 22)
PLACEHOLDER = (39, 39, 42)  # zinc-800
BORDER = (56, 56, 66)
TEXT = (244, 244, 245)  # zinc-100
MUTED = (161, 161, 170)  # zinc-400
BRAND = (237, 62, 81)  # brand-500 (rose)
ACCENT_RGB: dict[str, tuple[int, int, int]] = {
    "rose": (237, 62, 81),
    "amber": (245, 158, 11),
    "emerald": (16, 185, 129),
    "sky": (14, 165, 233),
    "violet": (139, 92, 246),
    "slate": (148, 163, 184),
}
MARGIN = 60
TITLE_WIDTH = 500
POSTER_H = 450
POSTER_W = 300
POSTERS_LEFT = 600
POSTERS_RIGHT = SIZE[0] - MARGIN

GRID_OPTIONS: tuple[dict[str, Any], ...] = (
    {"key": "fan", "label": _("Classic fan"), "slots": 4},
    {"key": "3x1", "label": "3x1", "slots": 3},
    {"key": "2x2", "label": "2x2", "slots": 4},
    {"key": "3x2", "label": "3x2", "slots": 6},
    {"key": "4x2", "label": "4x2", "slots": 8},
    {"key": "3x3", "label": "3x3", "slots": 9},
    {"key": "4x4", "label": "4x4", "slots": 16},
)
PRESET_GRIDS = frozenset(opt["key"] for opt in GRID_OPTIONS)

Font = ImageFont.FreeTypeFont | ImageFont.ImageFont

# Noto Sans covers Latin (incl. æ ø å), Greek and Cyrillic. CJK titles still show boxes.
FONT = Path(__file__).parent / "fonts" / "NotoSans-Regular.ttf"


def parse_grid(value: str | None) -> tuple[str, tuple[int, int] | None]:
    """Validate ``value`` as ``"fan"`` or ``"<cols>x<rows>"`` (1..6 each)."""
    raw = (value or "").strip().lower()
    if raw == "fan":
        return "fan", None
    match = _GRID_RE.match(raw)
    if match:
        cols, rows = int(match.group(1)), int(match.group(2))
        return f"{cols}x{rows}", (cols, rows)
    return "fan", None


def clean_grid(value: str | None) -> str:
    return parse_grid(value)[0]


def clean_ratio(value: str | None) -> str:
    raw = (value or "").strip().lower()
    return raw if raw in VALID_RATIOS else "landscape"


def clean_bool_flag(value: str | None, *, default: bool) -> bool:
    if value is None or value == "":
        return default
    raw = value.strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def grid_slots(grid: str) -> int:
    _, dims = parse_grid(grid)
    return OG_ITEMS if dims is None else dims[0] * dims[1]


def parse_item_ids(raw: str | None) -> list[int]:
    """Parse comma-separated positive TMDB IDs (deduplicated, capped at MAX_GRID_SLOTS)."""
    if not raw:
        return []
    seen: set[int] = set()
    out: list[int] = []
    for part in raw.split(","):
        val = parse_id(part.strip())
        if val is None or val <= 0 or val in seen:
            continue
        seen.add(val)
        out.append(val)
        if len(out) >= MAX_GRID_SLOTS:
            break
    return out


def format_item_ids(ids: Sequence[int]) -> str:
    return ",".join(str(i) for i in ids)


def resolve_items(
    lst: MovieList,
    *,
    limit: int = OG_ITEMS,
    custom_tmdb_ids: Sequence[int] | None = None,
    all_visible: Sequence[ListItem] | None = None,
) -> list[ListItem]:
    """Return up to ``limit`` visible items, ordered by ``custom_tmdb_ids`` when supplied."""
    if lst.pk is None:
        return []
    if not custom_tmdb_ids:
        if all_visible is not None:
            return list(all_visible[:limit])
        return list(access.visible_items(lst)[:limit])
    visible = list(all_visible) if all_visible is not None else list(access.visible_items(lst))
    by_tmdb = {item.movie.tmdb_id: item for item in visible}
    chosen: list[ListItem] = []
    picked: set[int] = set()
    for tmdb_id in custom_tmdb_ids:
        item = by_tmdb.get(tmdb_id)
        if item is not None and tmdb_id not in picked:
            chosen.append(item)
            picked.add(tmdb_id)
            if len(chosen) >= limit:
                return chosen
    for item in visible:
        if item.movie.tmdb_id not in picked:
            chosen.append(item)
            if len(chosen) >= limit:
                break
    return chosen


def clean_item_ids_for_list(
    lst: MovieList,
    raw: str | None,
    grid: str = "fan",
    *,
    all_visible: Sequence[ListItem] | None = None,
) -> list[int]:
    """Return only valid visible TMDB IDs belonging to ``lst`` (empty if matches default order)."""
    requested = parse_item_ids(raw)
    if not requested or lst.pk is None:
        return []
    limit = grid_slots(grid)
    visible = list(all_visible) if all_visible is not None else list(access.visible_items(lst))
    by_tmdb = {item.movie.tmdb_id for item in visible}
    valid = [tid for tid in requested if tid in by_tmdb][:limit]
    if not valid:
        return []
    default_prefix = [item.movie.tmdb_id for item in visible[: len(valid)]]
    if valid == default_prefix:
        return []
    return valid


@cache
def title_font() -> Font:
    return ImageFont.truetype(FONT, 64)


@cache
def grid_title_font() -> Font:
    return ImageFont.truetype(FONT, 52)


@cache
def story_title_font() -> Font:
    return ImageFont.truetype(FONT, 68)


@cache
def meta_font() -> Font:
    return ImageFont.truetype(FONT, 24)


@cache
def story_meta_font() -> Font:
    return ImageFont.truetype(FONT, 30)


@cache
def brand_font() -> Font:
    return ImageFont.truetype(FONT, 28)


@cache
def rank_font(size: int) -> Font:
    return ImageFont.truetype(FONT, size)


def _accent_color(lst: MovieList) -> tuple[int, int, int]:
    return ACCENT_RGB.get(getattr(lst, "accent", "rose") or "rose", BRAND)


def _poster_name(item: ListItem, *, width: int = 342) -> str:
    poster = item.display_poster
    if poster is None or poster.status != "ready":
        return "-"
    jpg = poster.files.get("jpg") or {}
    preferred = "185" if width <= 185 and "185" in jpg else "342"
    return str(jpg.get(preferred) or jpg.get("342") or next(iter(jpg.values()), "-"))


def og_hash(
    lst: MovieList,
    grid: str = "fan",
    custom_tmdb_ids: Sequence[int] | None = None,
    *,
    ratio: str = "landscape",
    show_ranks: bool = False,
    show_title: bool = True,
    all_visible: Sequence[ListItem] | None = None,
) -> str:
    """Changes when anything shown in the preview changes, and only then."""
    grid = clean_grid(grid)
    ratio = clean_ratio(ratio)
    accent = getattr(lst, "accent", "rose") or "rose"
    limit = grid_slots(grid)
    unlisted_salt = [lst.share_token] if lst.visibility == MovieList.Visibility.UNLISTED else []
    if (
        grid == "fan"
        and not custom_tmdb_ids
        and ratio == "landscape"
        and not show_ranks
        and show_title
        and accent == "rose"
    ):
        parts = ["v1", lst.title, *unlisted_salt]
    else:
        total_count = (
            len(all_visible)
            if all_visible is not None
            else (access.visible_items(lst).count() if lst.pk is not None else 0)
        )
        parts = [
            "v3",
            grid,
            ratio,
            "r1" if show_ranks else "r0",
            "t1" if show_title else "t0",
            accent,
            lst.title,
            lst.owner.public_name,
            str(total_count),
            *unlisted_salt,
        ]
    for item in resolve_items(
        lst, limit=limit, custom_tmdb_ids=custom_tmdb_ids, all_visible=all_visible
    ):
        parts += [str(item.movie.tmdb_id), _poster_name(item)]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def list_card_version(lst: MovieList, *, all_visible: Sequence[ListItem] | None = None) -> str:
    """Short version fingerprint across the list's first MAX_GRID_SLOTS items for cache busting."""
    total_count = (
        len(all_visible)
        if all_visible is not None
        else (access.visible_items(lst).count() if lst.pk is not None else 0)
    )
    parts = [
        lst.title,
        lst.owner.public_name,
        getattr(lst, "accent", "rose") or "rose",
        str(total_count),
    ]
    if lst.visibility == MovieList.Visibility.UNLISTED:
        parts.append(lst.share_token)
    for item in resolve_items(lst, limit=MAX_GRID_SLOTS, all_visible=all_visible):
        parts += [str(item.movie.tmdb_id), _poster_name(item)]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:12]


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


def _poster_image(
    item: ListItem, size: tuple[int, int] = (POSTER_W, POSTER_H)
) -> Image.Image | None:
    name = _poster_name(item, width=size[0])
    if name == "-":
        return None
    with contextlib.suppress(Exception), default_storage.open(name) as f:
        img = Image.open(f)
        img.load()
        return img.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    return None


def _draw_rank_badge(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    rank: int,
    poster_w: int,
    accent: tuple[int, int, int],
) -> None:
    font_size = max(12, min(28, int(poster_w * 0.16)))
    fnt = rank_font(font_size)
    label = f"#{rank}"
    text_w = int(fnt.getlength(label))
    pad_x = max(5, font_size // 3)
    pad_y = max(3, font_size // 5)
    bx0, by0 = x + 6, y + 6
    bx1, by1 = bx0 + text_w + 2 * pad_x, by0 + font_size + 2 * pad_y
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=max(4, font_size // 4), fill=(9, 9, 13))
    draw.rounded_rectangle(
        (bx0, by0, bx1, by1), radius=max(4, font_size // 4), outline=accent, width=2
    )
    draw.text((bx0 + pad_x, by0 + pad_y - 1), label, font=fnt, fill=TEXT)


def _render_fan(
    lst: MovieList,
    custom_tmdb_ids: Sequence[int] | None = None,
    *,
    show_ranks: bool = False,
    show_title: bool = True,
) -> bytes:
    img = Image.new("RGB", SIZE, BACKGROUND)
    draw = ImageDraw.Draw(img)
    accent = _accent_color(lst)

    items = resolve_items(lst, limit=OG_ITEMS, custom_tmdb_ids=custom_tmdb_ids)
    slots = max(len(items), 1)
    left_edge = POSTERS_LEFT if show_title else MARGIN
    step = (POSTERS_RIGHT - left_edge - POSTER_W) // max(slots - 1, 1)
    top = (SIZE[1] - POSTER_H) // 2
    for i in reversed(range(len(items))):
        x = left_edge + i * step if slots > 1 else POSTERS_RIGHT - POSTER_W
        poster = _poster_image(items[i])
        if poster is None:
            draw.rectangle((x, top, x + POSTER_W, top + POSTER_H), fill=PLACEHOLDER)
        else:
            img.paste(poster, (x, top))
        if show_ranks:
            _draw_rank_badge(draw, x, top, i + 1, POSTER_W, accent)

    if show_title:
        font = title_font()
        y = 80
        for line in wrap(lst.title, font, TITLE_WIDTH):
            draw.text((MARGIN, y), line, font=font, fill=TEXT)
            y += 76

    small = brand_font()
    base_y = SIZE[1] - MARGIN - 28
    draw.text((MARGIN, base_y), "thelist", font=small, fill=MUTED)
    draw.text((MARGIN + small.getlength("thelist"), base_y), ".video", font=small, fill=accent)

    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue()


def _paste_poster_grid(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    items: list[ListItem],
    cols: int,
    rows: int,
    stage: tuple[int, int, int, int],
    *,
    show_ranks: bool,
    accent: tuple[int, int, int],
) -> None:
    stage_left, stage_top, stage_right, stage_bottom = stage
    draw.rounded_rectangle(
        stage,
        radius=20,
        fill=STAGE_BG,
        outline=BORDER,
        width=1,
    )
    pad = 18 if max(cols, rows) <= 4 else 14
    gap = 12 if max(cols, rows) <= 2 else (8 if max(cols, rows) <= 4 else 6)
    inner_w = (stage_right - stage_left) - 2 * pad
    inner_h = (stage_bottom - stage_top) - 2 * pad
    max_cw = (inner_w - (cols - 1) * gap) / cols
    max_ch = (inner_h - (rows - 1) * gap) / rows
    ph = max(1, int(min(max_ch, max_cw * 1.5)))
    pw = max(1, round(ph * 2 / 3))

    grid_w = cols * pw + (cols - 1) * gap
    grid_h = rows * ph + (rows - 1) * gap
    origin_x = stage_left + pad + (inner_w - grid_w) // 2
    origin_y = stage_top + pad + (inner_h - grid_h) // 2

    slots = cols * rows
    for idx in range(slots):
        r, c = divmod(idx, cols)
        x = origin_x + c * (pw + gap)
        y = origin_y + r * (ph + gap)
        poster = _poster_image(items[idx], (pw, ph)) if idx < len(items) else None
        if poster is not None:
            img.paste(poster, (x, y))
            draw.rectangle((x, y, x + pw, y + ph), outline=BORDER, width=1)
        else:
            draw.rectangle((x, y, x + pw, y + ph), fill=PLACEHOLDER, outline=BORDER, width=1)
        if show_ranks and idx < len(items):
            _draw_rank_badge(draw, x, y, idx + 1, pw, accent)


def _render_grid(
    lst: MovieList,
    cols: int,
    rows: int,
    custom_tmdb_ids: Sequence[int] | None = None,
    *,
    show_ranks: bool = False,
    show_title: bool = True,
) -> bytes:
    img = Image.new("RGB", SIZE, BACKGROUND)
    draw = ImageDraw.Draw(img)
    accent = _accent_color(lst)

    draw.rectangle((0, 0, SIZE[0], 5), fill=accent)

    stage = (
        (516, 36, SIZE[0] - 40, SIZE[1] - 36)
        if show_title
        else (40, 32, SIZE[0] - 40, SIZE[1] - 72)
    )
    items = resolve_items(lst, limit=cols * rows, custom_tmdb_ids=custom_tmdb_ids)
    _paste_poster_grid(img, draw, items, cols, rows, stage, show_ranks=show_ranks, accent=accent)

    if show_title:
        left_w = 420
        draw.rounded_rectangle((MARGIN, 68, MARGIN + 48, 74), radius=3, fill=accent)

        font = grid_title_font()
        y = 98
        for line in wrap(lst.title, font, left_w, max_lines=3):
            draw.text((MARGIN, y), line, font=font, fill=TEXT)
            y += 64

        total_movies = access.visible_items(lst).count() if lst.pk else len(items)
        noun = "movie" if total_movies == 1 else "movies"
        meta = f"{total_movies} {noun} · {cols}x{rows} grid"
        draw.text((MARGIN, y + 18), meta, font=meta_font(), fill=MUTED)
        byline = f"by {lst.owner.public_name}"
        for line in wrap(byline, meta_font(), left_w, max_lines=1):
            draw.text((MARGIN, y + 52), line, font=meta_font(), fill=MUTED)

    small = brand_font()
    base_y = SIZE[1] - (MARGIN + 24 if show_title else 52)
    draw.text((MARGIN if show_title else 44, base_y), "thelist", font=small, fill=MUTED)
    draw.text(
        ((MARGIN if show_title else 44) + small.getlength("thelist"), base_y),
        ".video",
        font=small,
        fill=accent,
    )

    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue()


def _render_story(
    lst: MovieList,
    cols: int,
    rows: int,
    custom_tmdb_ids: Sequence[int] | None = None,
    *,
    show_ranks: bool = False,
    show_title: bool = True,
) -> bytes:
    """9:16 vertical 1080x1920 JPEG for Instagram, WhatsApp, and TikTok Stories."""
    w, h = STORY_SIZE
    img = Image.new("RGB", STORY_SIZE, BACKGROUND)
    draw = ImageDraw.Draw(img)
    accent = _accent_color(lst)

    draw.rectangle((0, 0, w, 10), fill=accent)

    stage_top = 84
    if show_title:
        draw.rounded_rectangle((64, 72, 136, 80), radius=4, fill=accent)
        font = story_title_font()
        y = 108
        for line in wrap(lst.title, font, w - 128, max_lines=2):
            draw.text((64, y), line, font=font, fill=TEXT)
            y += 84
        total_movies = access.visible_items(lst).count() if lst.pk else 0
        noun = "movie" if total_movies == 1 else "movies"
        meta = f"{total_movies} {noun} · by {lst.owner.public_name}"
        for line in wrap(meta, story_meta_font(), w - 128, max_lines=1):
            draw.text((64, y + 12), line, font=story_meta_font(), fill=MUTED)
        stage_top = y + 76

    stage = (52, stage_top, w - 52, h - 130)
    items = resolve_items(lst, limit=cols * rows, custom_tmdb_ids=custom_tmdb_ids)
    _paste_poster_grid(img, draw, items, cols, rows, stage, show_ranks=show_ranks, accent=accent)

    small = story_meta_font()
    brand_w = small.getlength("thelist.video")
    bx = (w - brand_w) / 2
    by = h - 84
    draw.text((bx, by), "thelist", font=small, fill=MUTED)
    draw.text((bx + small.getlength("thelist"), by), ".video", font=small, fill=accent)

    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue()


def render_og(
    lst: MovieList,
    grid: str = "fan",
    custom_tmdb_ids: Sequence[int] | None = None,
    *,
    ratio: str = "landscape",
    show_ranks: bool = False,
    show_title: bool = True,
) -> bytes:
    _, dims = parse_grid(grid)
    ratio = clean_ratio(ratio)
    if ratio == "story":
        cols, rows = dims if dims is not None else (2, 2)
        return _render_story(
            lst,
            cols,
            rows,
            custom_tmdb_ids=custom_tmdb_ids,
            show_ranks=show_ranks,
            show_title=show_title,
        )
    if dims is None:
        return _render_fan(
            lst, custom_tmdb_ids=custom_tmdb_ids, show_ranks=show_ranks, show_title=show_title
        )
    return _render_grid(
        lst,
        dims[0],
        dims[1],
        custom_tmdb_ids=custom_tmdb_ids,
        show_ranks=show_ranks,
        show_title=show_title,
    )


def get_or_render_card(
    lst: MovieList,
    grid: str = "fan",
    custom_tmdb_ids: Sequence[int] | None = None,
    *,
    ratio: str = "landscape",
    show_ranks: bool = False,
    show_title: bool = True,
) -> bytes:
    """Return JPEG bytes for the requested card options.

    Only the default card (the list's own preview, rendered by the worker) is read from
    disk. Every other variant is drawn in memory: anyone may ask for any of them, so
    storing them would let anonymous requests fill MEDIA_ROOT. The card views carry their
    own rate limit (``ratelimit.card``) for the CPU this costs.
    """
    grid = clean_grid(grid)
    ratio = clean_ratio(ratio)
    is_default_fan = grid == "fan" and ratio == "landscape" and not show_ranks and show_title
    if is_default_fan and not custom_tmdb_ids and lst.og_image:
        digest = og_hash(lst, grid=grid, ratio=ratio, show_ranks=show_ranks, show_title=show_title)
        if lst.og_hash == digest:
            with contextlib.suppress(Exception), default_storage.open(lst.og_image) as f:
                return bytes(f.read())
    return render_og(
        lst,
        grid=grid,
        custom_tmdb_ids=custom_tmdb_ids,
        ratio=ratio,
        show_ranks=show_ranks,
        show_title=show_title,
    )
