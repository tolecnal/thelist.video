"""List display views, runtime summaries, grouping, and preference resolution."""

from collections import defaultdict
from typing import Any
from urllib.parse import urlencode

from django.http import HttpRequest
from django.utils.translation import gettext as _

from thelist.lists import access
from thelist.lists.models import ListItem, WatchSession


def resolve_view(request: HttpRequest) -> tuple[str, bool, bool]:
    """Return ``(view_mode, from_query, from_cookie)``.

    Explicit valid ``?view=`` wins over the saved cookie, which wins over ``"standard"``.
    Invalid query values are ignored rather than persisted.
    """
    raw_query = access.normalize_view(request.GET.get("view"))
    if raw_query is not None:
        return raw_query, True, False
    raw_cookie = access.normalize_view(request.COOKIES.get(access.LIST_VIEW_COOKIE))
    if raw_cookie is not None:
        return raw_cookie, False, True
    return "standard", False, False


def format_runtime(minutes: int | None) -> str:
    """Format a runtime in minutes as e.g. ``'2h 15m'``, ``'2h'``, ``'45m'``, or ``''``."""
    if not minutes or minutes <= 0:
        return ""
    hours, rem = divmod(minutes, 60)
    if hours and rem:
        return f"{hours}h {rem}m"
    if hours:
        return f"{hours}h"
    return f"{rem}m"


def attach_display_meta(items: list[ListItem]) -> None:
    """Attach 1-based rank and formatted runtime string onto each item for templates."""
    for idx, item in enumerate(items, start=1):
        item.rank = idx  # type: ignore[attr-defined]
        item.runtime_label = format_runtime(item.movie.runtime)  # type: ignore[attr-defined]


def build_list_summary(
    items: list[ListItem], active_session: WatchSession | None
) -> dict[str, Any]:
    """Aggregate movie counts and total/remaining runtimes for the list."""
    count = len(items)
    total_minutes = 0
    runtime_count = 0
    watched_count = 0
    watched_minutes = 0
    remaining_minutes = 0
    for item in items:
        rt = item.movie.runtime or 0
        if rt > 0:
            total_minutes += rt
            runtime_count += 1
        entry = getattr(item, "watch_entry", None)
        if entry is not None:
            watched_count += 1
            if rt > 0:
                watched_minutes += rt
        elif rt > 0:
            remaining_minutes += rt
    return {
        "count": count,
        "total_minutes": total_minutes,
        "total_runtime_label": format_runtime(total_minutes),
        "runtime_count": runtime_count,
        "missing_runtime_count": count - runtime_count,
        "has_session": active_session is not None,
        "watched_count": watched_count,
        "unwatched_count": count - watched_count,
        "watched_runtime_label": format_runtime(watched_minutes),
        "remaining_runtime_label": format_runtime(remaining_minutes),
    }


def _group_payload(key: str, label: str, group_items: list[ListItem]) -> dict[str, Any]:
    minutes = sum(it.movie.runtime for it in group_items if it.movie.runtime)
    return {
        "key": key,
        "label": label,
        "items": group_items,
        "count": len(group_items),
        "runtime_label": format_runtime(minutes),
    }


def build_item_groups(
    items: list[ListItem],
    active_session: WatchSession | None,
    *,
    sort: str = "custom",
) -> list[dict[str, Any]]:
    """Group items for the Grouped / Timeline view.

    - With an active watch checklist: Unwatched vs. Watched.
    - Without an active watch checklist: by release decade (newest first, or oldest first
      when ``sort == "year_asc"``), with unknown release years at the end.
    """
    if not items:
        return []
    if active_session is not None:
        unwatched = [it for it in items if getattr(it, "watch_entry", None) is None]
        watched = [it for it in items if getattr(it, "watch_entry", None) is not None]
        groups: list[dict[str, Any]] = []
        if unwatched:
            groups.append(_group_payload("unwatched", _("Unwatched"), unwatched))
        if watched:
            groups.append(_group_payload("watched", _("Watched"), watched))
        return groups

    decades: dict[int, list[ListItem]] = defaultdict(list)
    unknown: list[ListItem] = []
    for item in items:
        if item.movie.release_date is not None:
            decade = (item.movie.release_date.year // 10) * 10
            decades[decade].append(item)
        else:
            unknown.append(item)
    reverse = sort != "year_asc"
    groups = [
        _group_payload(f"decade-{d}", f"{d}s", decades[d]) for d in sorted(decades, reverse=reverse)
    ]
    if unknown:
        groups.append(_group_payload("unknown", _("Unknown year"), unknown))
    return groups


def available_genres(items: list[ListItem]) -> list[str]:
    """Sorted unique genre names present across ``items``."""
    found: set[str] = set()
    for item in items:
        for genre in item.movie.genres or []:
            if isinstance(genre, str) and genre.strip():
                found.add(genre.strip())
    return sorted(found)


def filter_items(
    items: list[ListItem],
    *,
    query: str = "",
    genre: str = "",
    unwatched_only: bool = False,
    has_session: bool = False,
) -> list[ListItem]:
    """Filter already-loaded list items by text, genre, and/or unwatched status."""
    q = query.strip().lower()
    g = genre.strip()
    out = items
    if q:
        out = [
            it
            for it in out
            if q in it.movie.title.lower()
            or q in (it.movie.original_title or "").lower()
            or q in (it.note or "").lower()
            or (it.movie.release_date is not None and q == str(it.movie.release_date.year))
        ]
    if g:
        out = [it for it in out if g in (it.movie.genres or [])]
    if unwatched_only and has_session:
        out = [it for it in out if getattr(it, "watch_entry", None) is None]
    return out


def build_view_links(
    path: str,
    *,
    current_view: str,
    sort: str,
    grid: str,
    active_session: WatchSession | None,
    filter_q: str = "",
    filter_genre: str = "",
    filter_unwatched: bool = False,
) -> list[dict[str, Any]]:
    """Build URLs for the view switcher preserving sort, filters, grid, and checklist."""
    base_params: dict[str, str] = {}
    if sort != "custom":
        base_params["sort"] = sort
    if grid and grid != "fan":
        base_params["grid"] = grid
    if active_session is not None:
        base_params["watch"] = str(active_session.pk)
    if filter_q:
        base_params["q"] = filter_q
    if filter_genre:
        base_params["genre"] = filter_genre
    if filter_unwatched and active_session is not None:
        base_params["unwatched"] = "1"
    links: list[dict[str, Any]] = []
    for key, label in access.VIEW_OPTIONS:
        params = {**base_params, "view": key}
        links.append(
            {
                "key": key,
                "label": label,
                "url": f"{path}?{urlencode(params)}",
                "active": key == current_view,
            }
        )
    return links


# Visitors get a list 100 movies at a time ("Show more" loads the next 100), so one
# request never renders a whole 500-movie list. Owners always see all of theirs.
LIST_PAGE_SIZE = 100


def page_window(total: int, raw_page: str | None) -> tuple[int, int, int]:
    """``(page, start, stop)`` for a 1-based page number from the query string. A missing,
    malformed or out-of-range number gives the nearest real page."""
    from thelist.core.params import parse_id

    last = max(1, -(-total // LIST_PAGE_SIZE))
    page = min(max(parse_id(raw_page) or 1, 1), last)
    start = (page - 1) * LIST_PAGE_SIZE
    return page, start, min(start + LIST_PAGE_SIZE, total)


def page_groups(groups: list[dict[str, Any]], start: int, stop: int) -> list[dict[str, Any]]:
    """The part of each group that falls in ``[start, stop)`` of the groups' running order.

    A group keeps its full ``count``; ``continued`` marks one that began on an earlier
    page, so "Show more" adds to its open section instead of starting a second one.
    """
    out: list[dict[str, Any]] = []
    offset = 0
    for group in groups:
        size = len(group["items"])
        lo, hi = max(start, offset), min(stop, offset + size)
        if lo < hi:
            out.append(
                {
                    **group,
                    "items": group["items"][lo - offset : hi - offset],
                    "continued": lo > offset,
                }
            )
        offset += size
    return out
