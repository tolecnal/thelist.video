"""Personal physical & digital movie collection (OwnedCopy) and badge helpers."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Max, Q
from django.db.models.functions import Lower
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from thelist.accounts.models import User
from thelist.catalog import barcodes
from thelist.catalog.importer import AdultTitleRejected, import_movie
from thelist.catalog.models import Movie
from thelist.catalog.search import search_movies
from thelist.catalog.tasks import ensure_posters, queue_thumbs
from thelist.catalog.tmdb import TmdbError, TmdbNotFound
from thelist.core.params import parse_id, parse_tmdb_id
from thelist.core.ratelimit import ratelimit
from thelist.core.responses import unavailable
from thelist.lists import access
from thelist.lists.models import MovieList, OwnedCopy

COLLECTION_PER_PAGE = 40
LOCATION_MAX_LENGTH = 60
UNPLACED_FILTER = "__none__"
VALID_SORTS: frozenset[str] = frozenset({"recent", "title", "location"})
_NAT_SPLIT_RE = re.compile(r"([0-9]+)")
FORMAT_RANK: dict[str, int] = {code: idx for idx, code in enumerate(OwnedCopy.FORMAT_ORDER)}
FORMAT_CHOICES: tuple[tuple[str, str], ...] = tuple(
    (code, str(OwnedCopy.Format(code).label)) for code in OwnedCopy.FORMAT_ORDER
)
VALID_FORMATS: frozenset[str] = frozenset(OwnedCopy.FORMAT_ORDER)
VALID_SPECIALS: frozenset[str] = frozenset({"steelbook", "collectors"})


def _natural_location_key(value: str) -> tuple[int, tuple[tuple[int, int, str], ...]]:
    """Sort numeric and named shelf locations naturally ('2' < '10' < 'Shelf01' < 'Shelf10').

    Empty locations sort last.
    """
    cleaned = value.strip()
    if not cleaned:
        return (1, ())
    parts: list[tuple[int, int, str]] = []
    for token in _NAT_SPLIT_RE.split(cleaned):
        if not token:
            continue
        if token.isdigit():
            parts.append((0, int(token), ""))
        else:
            parts.append((1, 0, token.casefold()))
    return (0, tuple(parts))


def _user_locations(user_id: int) -> list[tuple[str, int]]:
    """Return naturally-sorted (location, copy_count) pairs for a user's placed copies."""
    rows = (
        OwnedCopy.objects.filter(user_id=user_id, movie__is_adult=False)
        .exclude(location="")
        .values_list("location")
        .annotate(n=Count("pk"))
        .values_list("location", "n")
    )
    return sorted(
        ((loc, int(n)) for loc, n in rows), key=lambda item: _natural_location_key(item[0])
    )


def _private_no_store(response: HttpResponse) -> HttpResponse:
    response["X-Robots-Tag"] = "noindex, nofollow"
    patch_cache_control(response, private=True, no_store=True)
    return response


def sort_copies(copies: Iterable[OwnedCopy]) -> list[OwnedCopy]:
    """Order copies in canonical format order (4K UHD through Other)."""
    return sorted(copies, key=lambda c: (FORMAT_RANK.get(c.format, 99), c.pk or 0))


def movie_owned_context(user: Any, movie: Movie) -> dict[str, Any]:
    """Template context for the movie page's 'In your collection' panel."""
    if not getattr(user, "is_authenticated", False):
        return {"owned_panel": None}
    copies = sort_copies(OwnedCopy.objects.filter(user_id=user.pk, movie=movie))
    by_format = {c.format: c for c in copies}
    format_options = [
        {
            "code": code,
            "label": label,
            "owned": code in by_format,
            "copy": by_format.get(code),
            "is_physical": code in OwnedCopy.PHYSICAL_FORMATS,
        }
        for code, label in FORMAT_CHOICES
    ]
    return {
        "owned_panel": {
            "movie": movie,
            "copies": copies,
            "format_options": format_options,
            "locations": [loc for loc, _ in _user_locations(user.pk)],
        }
    }


def editor_owned_context(user: Any, movie: Movie, item_id: int | None = None) -> dict[str, Any]:
    """Template context for the compact quick-toggle bar inside a list editor item."""
    copies = sort_copies(OwnedCopy.objects.filter(user_id=user.pk, movie=movie))
    owned_codes = {c.format for c in copies}
    return {
        "movie": movie,
        "item_id": item_id,
        "owned_copies": copies,
        "format_options": [
            {"code": code, "label": label, "owned": code in owned_codes}
            for code, label in FORMAT_CHOICES
        ],
    }


def _copies_by_movie(user_id: int, movie_ids: Sequence[int]) -> dict[int, list[OwnedCopy]]:
    if not movie_ids:
        return {}
    grouped: dict[int, list[OwnedCopy]] = defaultdict(list)
    for copy in OwnedCopy.objects.filter(user_id=user_id, movie_id__in=movie_ids):
        grouped[copy.movie_id].append(copy)
    return {mid: sort_copies(cs) for mid, cs in grouped.items()}


def attach_owned_copies(
    items: Sequence[Any],
    *,
    viewer: Any,
    lst: MovieList | None = None,
    editor: bool = False,
) -> None:
    """Attach owned format badges to ListItems in at most 1-2 batched queries (zero N+1).

    Sets on each item:
      - ``owned_copies``: signed-in viewer's own copies (or list owner's in editor mode).
      - ``owned_format_options``: (editor mode only) 7 format dicts for quick-toggling.
      - ``public_owner_copies``: list owner's copies when viewing someone else's PUBLIC list
        and the owner explicitly opted in via ``User.show_owned_badges``.
    """
    movie_ids = list({item.movie_id for item in items})
    viewer_id = viewer.pk if getattr(viewer, "is_authenticated", False) else None
    is_owner = lst is not None and viewer_id is not None and viewer_id == lst.owner_id

    viewer_map = _copies_by_movie(viewer_id, movie_ids) if viewer_id is not None else {}

    show_public_owner = (
        not editor
        and lst is not None
        and not is_owner
        and lst.visibility == MovieList.Visibility.PUBLIC
        and access.can_have_preview(lst)
        and bool(lst.owner.show_owned_badges)
    )
    owner_map = _copies_by_movie(lst.owner_id, movie_ids) if show_public_owner and lst else {}

    for item in items:
        mine = viewer_map.get(item.movie_id, [])
        item.owned_copies = mine
        item.public_owner_copies = owner_map.get(item.movie_id, [])
        if editor:
            owned_codes = {c.format for c in mine}
            item.owned_format_options = [
                {"code": code, "label": label, "owned": code in owned_codes}
                for code, label in FORMAT_CHOICES
            ]


def _safe_redirect(request: HttpRequest, fallback: str) -> HttpResponseRedirect:
    next_url = request.POST.get("next", "").strip()
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
        return HttpResponseRedirect(next_url)
    return HttpResponseRedirect(fallback)


@login_required
@require_GET
def collection(request: HttpRequest) -> HttpResponse:
    """Private movie collection page with format/edition filters and stats."""
    user = cast(User, request.user)
    base = OwnedCopy.objects.filter(user=user, movie__is_adult=False)

    # Whole-collection summary stats (independent of active filter).
    overall = base.aggregate(
        total_copies=Count("pk"),
        total_movies=Count("movie", distinct=True),
        physical_copies=Count("pk", filter=Q(format__in=OwnedCopy.PHYSICAL_FORMATS)),
        digital_copies=Count("pk", filter=Q(format=OwnedCopy.Format.DIGITAL)),
        special_copies=Count("pk", filter=Q(is_steelbook=True) | Q(is_collectors=True)),
    )
    counts_by_format: dict[str, int] = dict(
        base.values_list("format").annotate(n=Count("pk")).values_list("format", "n")
    )
    user_location_counts = _user_locations(user.pk)
    unplaced_count = base.filter(location="").count()

    selected_format = request.GET.get("format", "").strip()
    if selected_format not in VALID_FORMATS:
        selected_format = ""
    selected_special = request.GET.get("special", "").strip()
    if selected_special not in VALID_SPECIALS:
        selected_special = ""
    selected_location = request.GET.get("location", "").strip()[:LOCATION_MAX_LENGTH]
    sort = request.GET.get("sort", "recent").strip()
    if sort not in VALID_SORTS:
        sort = "recent"
    q = request.GET.get("q", "").strip()[:100]

    scoped = base
    if selected_format:
        scoped = scoped.filter(format=selected_format)
    if selected_special == "steelbook":
        scoped = scoped.filter(is_steelbook=True)
    elif selected_special == "collectors":
        scoped = scoped.filter(is_collectors=True)
    if selected_location == UNPLACED_FILTER:
        scoped = scoped.filter(location="")
    elif selected_location:
        scoped = scoped.filter(location=selected_location)
    if q:
        scoped = scoped.filter(
            Q(movie__title__icontains=q)
            | Q(movie__original_title__icontains=q)
            | Q(location__icontains=q)
            | Q(note__icontains=q)
        )

    # Paginate by distinct movie in the selected order, then hydrate all matching copies.
    if sort == "title":
        movie_rows: Any = (
            scoped.values("movie_id")
            .annotate(sort_title=Lower("movie__title"))
            .order_by("sort_title", "movie_id")
        )
        paginator = Paginator(movie_rows, COLLECTION_PER_PAGE)
        page_obj = paginator.get_page(request.GET.get("page"))
        page_movie_ids = [row["movie_id"] for row in page_obj.object_list]
    elif sort == "location":
        loc_by_movie: dict[int, tuple[tuple[int, tuple[tuple[int, int, str], ...]], str]] = {}
        for mid, loc, title in scoped.values_list("movie_id", "location", "movie__title"):
            key = _natural_location_key(loc)
            prev = loc_by_movie.get(mid)
            if prev is None or key < prev[0]:
                loc_by_movie[mid] = (key, title.casefold())
        ordered_mids = [
            mid
            for mid, _meta in sorted(
                loc_by_movie.items(), key=lambda pair: (pair[1][0], pair[1][1], pair[0])
            )
        ]
        paginator = Paginator(ordered_mids, COLLECTION_PER_PAGE)
        page_obj = paginator.get_page(request.GET.get("page"))
        page_movie_ids = list(page_obj.object_list)
    else:
        movie_rows = (
            scoped.values("movie_id")
            .annotate(last_updated=Max("updated_at"), last_pk=Max("pk"))
            .order_by("-last_updated", "-last_pk")
        )
        paginator = Paginator(movie_rows, COLLECTION_PER_PAGE)
        page_obj = paginator.get_page(request.GET.get("page"))
        page_movie_ids = [row["movie_id"] for row in page_obj.object_list]

    movies_by_id = {
        m.pk: m
        for m in Movie.objects.filter(pk__in=page_movie_ids)
        .select_related("default_poster")
        .defer(*(f.removeprefix("movie__") for f in access.HEAVY_MOVIE_FIELDS))
    }
    copies_grouped: dict[int, list[OwnedCopy]] = defaultdict(list)
    for copy in scoped.filter(movie_id__in=page_movie_ids):
        copies_grouped[copy.movie_id].append(copy)

    entries = [
        {
            "movie": movies_by_id[mid],
            "copies": sort_copies(copies_grouped[mid]),
        }
        for mid in page_movie_ids
        if mid in movies_by_id
    ]

    format_filters = [
        {
            "code": code,
            "label": label,
            "count": counts_by_format.get(code, 0),
            "active": selected_format == code,
        }
        for code, label in FORMAT_CHOICES
    ]
    location_filters = [
        {
            "value": loc,
            "count": count,
            "active": selected_location == loc,
        }
        for loc, count in user_location_counts
    ]
    filter_params: dict[str, str] = {}
    if selected_format:
        filter_params["format"] = selected_format
    if selected_special:
        filter_params["special"] = selected_special
    if selected_location:
        filter_params["location"] = selected_location
    if sort != "recent":
        filter_params["sort"] = sort
    if q:
        filter_params["q"] = q

    context = {
        "entries": entries,
        "page_obj": page_obj,
        "page_qs": urlencode(filter_params),
        "selected_format": selected_format,
        "selected_special": selected_special,
        "selected_location": selected_location,
        "unplaced_filter": UNPLACED_FILTER,
        "sort": sort,
        "q": q,
        "has_filters": bool(selected_format or selected_special or selected_location or q),
        "format_filters": format_filters,
        "location_filters": location_filters,
        "show_location_pills": 0 < len(location_filters) <= 12,
        "unplaced_count": unplaced_count,
        "user_locations": [loc for loc, _ in user_location_counts],
        "format_choices": FORMAT_CHOICES,
        "total_movies": overall["total_movies"],
        "total_copies": overall["total_copies"],
        "physical_copies": overall["physical_copies"],
        "digital_copies": overall["digital_copies"],
        "special_copies": overall["special_copies"],
        "show_owned_badges": user.show_owned_badges,
    }
    return _private_no_store(render(request, "lists/collection.html", context))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def toggle_copy(request: HttpRequest, tmdb_id: int) -> HttpResponse:
    """Toggle ownership of one format for a movie (add if missing, remove if present)."""
    fmt = request.POST.get("format", "").strip()
    if fmt not in VALID_FORMATS:
        return HttpResponseBadRequest("Invalid format.")
    movie = get_object_or_404(Movie.objects.visible(), tmdb_id=tmdb_id)
    user = cast(User, request.user)

    deleted, _counts = OwnedCopy.objects.filter(user=user, movie=movie, format=fmt).delete()
    if not deleted:
        OwnedCopy.objects.bulk_create(
            [OwnedCopy(user=user, movie=movie, format=fmt)], ignore_conflicts=True
        )

    if not request.headers.get("HX-Request"):
        return _safe_redirect(request, movie.get_absolute_url())

    if request.POST.get("context") == "editor":
        item_id = parse_id(request.POST.get("item_id", "").strip())
        return _private_no_store(
            render(
                request,
                "lists/_item_owned_editor.html",
                editor_owned_context(user, movie, item_id=item_id),
            )
        )
    return _private_no_store(
        render(request, "lists/_owned_panel.html", movie_owned_context(user, movie))
    )


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def update_details(request: HttpRequest, tmdb_id: int) -> HttpResponse:
    """Update edition flags (Steelbook / Collector's Edition) and note for an owned copy."""
    fmt = request.POST.get("format", "").strip()
    if fmt not in VALID_FORMATS:
        return HttpResponseBadRequest("Invalid format.")
    movie = get_object_or_404(Movie.objects.visible(), tmdb_id=tmdb_id)
    user = cast(User, request.user)
    copy = get_object_or_404(OwnedCopy, user=user, movie=movie, format=fmt)

    copy.is_steelbook = request.POST.get("is_steelbook") in ("1", "on", "true")
    copy.is_collectors = request.POST.get("is_collectors") in ("1", "on", "true")
    copy.location = request.POST.get("location", "").strip()[:LOCATION_MAX_LENGTH]
    copy.note = request.POST.get("note", "").strip()[:160]
    copy.save(update_fields=["is_steelbook", "is_collectors", "location", "note", "updated_at"])

    if not request.headers.get("HX-Request"):
        return _safe_redirect(request, movie.get_absolute_url())
    ctx = movie_owned_context(user, movie)
    ctx["saved_format"] = fmt
    return _private_no_store(render(request, "lists/_owned_panel.html", ctx))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def update_copy_location(request: HttpRequest, copy_id: int) -> HttpResponse:
    """Update the shelf/slot placement of a specific OwnedCopy belonging to the signed-in user."""
    user = cast(User, request.user)
    copy = get_object_or_404(OwnedCopy.objects.select_related("movie"), pk=copy_id, user=user)
    copy.location = request.POST.get("location", "").strip()[:LOCATION_MAX_LENGTH]
    copy.save(update_fields=["location", "updated_at"])

    if not request.headers.get("HX-Request"):
        return _safe_redirect(request, reverse("lists:collection"))

    return _private_no_store(
        render(
            request,
            "lists/_collection_copy_row.html",
            {
                "copy": copy,
                "movie": copy.movie,
                "location_saved": True,
                "next_url": request.POST.get("next", "").strip() or reverse("lists:collection"),
            },
        )
    )


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def remove_copy(request: HttpRequest, copy_id: int) -> HttpResponse:
    """Remove a specific OwnedCopy belonging to the signed-in user."""
    user = cast(User, request.user)
    copy = get_object_or_404(OwnedCopy, pk=copy_id, user=user)
    copy.delete()
    return _safe_redirect(request, reverse("lists:collection"))


def _owned_formats_by_tmdb(user_id: int, tmdb_ids: Sequence[int]) -> dict[int, list[str]]:
    if not tmdb_ids:
        return {}
    grouped: dict[int, list[OwnedCopy]] = defaultdict(list)
    for copy in OwnedCopy.objects.filter(
        user_id=user_id, movie__tmdb_id__in=tmdb_ids
    ).select_related("movie"):
        grouped[copy.movie.tmdb_id].append(copy)
    return {
        tid: [str(c.get_format_display()) for c in sort_copies(cs)] for tid, cs in grouped.items()
    }


@login_required
@require_GET
@ratelimit("search", "ratelimit.search")
def collection_search(request: HttpRequest) -> HttpResponse:
    """Search TMDB directly from /collection/ to add movies without adding them to a list."""
    q = request.GET.get("q", "").strip()[:100]
    link_barcode = barcodes.normalize_barcode(request.GET.get("barcode", "")) or ""
    default_format = request.GET.get("format", "").strip()
    if default_format not in VALID_FORMATS:
        default_format = OwnedCopy.Format.BLURAY

    status, error, reason = 200, "", ""
    results: list[dict[str, Any]] = []
    if q:
        try:
            hits = search_movies(q)
            queue_thumbs(hits)
            owned_map = _owned_formats_by_tmdb(
                cast(User, request.user).pk, [h.tmdb_id for h in hits]
            )
            results = [
                {
                    "tmdb_id": h.tmdb_id,
                    "title": h.title,
                    "year": str(h.year) if h.year else "",
                    "poster_obj": SimpleNamespace(
                        tmdb_id=h.tmdb_id,
                        poster_path=h.poster_path,
                        movie=h.movie,
                    ),
                    "owned_labels": owned_map.get(h.tmdb_id, []),
                }
                for h in hits[:10]
            ]
        except TmdbError as exc:
            status, error, reason = (
                503,
                _("TMDB is busy right now. Please try again in a moment."),
                str(exc),
            )

    context = {
        "q": q,
        "results": results,
        "error": error,
        "format_choices": FORMAT_CHOICES,
        "default_format": default_format,
        "link_barcode": link_barcode,
    }
    response = _private_no_store(
        render(request, "lists/_collection_add_results.html", context, status=status)
    )
    return unavailable(response, reason) if status == 503 else response


@login_required
@require_GET
@ratelimit("search", "ratelimit.search")
def collection_barcode_lookup(request: HttpRequest) -> HttpResponse:
    """Look up a physical DVD/Blu-ray/4K barcode via local cache, Disq GraphQL, or UPCitemdb."""
    raw_code = request.GET.get("code", "").strip()[:32]
    result = barcodes.lookup_barcode(raw_code)
    owned_map = _owned_formats_by_tmdb(
        cast(User, request.user).pk,
        [int(c["tmdb_id"]) for c in result.candidates if c.get("tmdb_id")],
    )
    for cand in result.candidates:
        cand["owned_labels"] = owned_map.get(int(cand["tmdb_id"]), [])
        cand["poster_obj"] = SimpleNamespace(
            tmdb_id=int(cand["tmdb_id"]),
            poster_path=str(cand.get("poster_path") or ""),
            movie=cand.get("movie"),
        )

    selected_format = (
        result.detected_format
        if result.detected_format in VALID_FORMATS
        else OwnedCopy.Format.BLURAY
    )
    context = {
        "result": result,
        "format_choices": FORMAT_CHOICES,
        "selected_format": selected_format,
    }
    return _private_no_store(render(request, "lists/_collection_barcode_results.html", context))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def collection_add(request: HttpRequest) -> HttpResponse:
    """Import a TMDB movie if needed and add an OwnedCopy directly to the user's collection."""
    tmdb_id = parse_tmdb_id(request.POST.get("tmdb_id", "").strip())
    fmt = request.POST.get("format", "").strip()
    if tmdb_id is None or fmt not in VALID_FORMATS:
        return HttpResponseBadRequest("Invalid movie or format.")

    try:
        movie = import_movie(tmdb_id)
    except (AdultTitleRejected, TmdbNotFound) as exc:
        raise Http404 from exc
    except TmdbError as exc:
        if request.headers.get("HX-Request"):
            resp = _private_no_store(
                render(
                    request,
                    "lists/_collection_added.html",
                    {"error": _("TMDB is busy right now. Please try again in a moment.")},
                    status=503,
                )
            )
            return unavailable(resp, str(exc))
        return unavailable(HttpResponse(_("TMDB is busy right now."), status=503), str(exc))

    if movie.default_poster is not None:
        ensure_posters([movie.default_poster])
    user = cast(User, request.user)
    is_steelbook = request.POST.get("is_steelbook") in ("1", "on", "true")
    is_collectors = request.POST.get("is_collectors") in ("1", "on", "true")
    location = request.POST.get("location", "").strip()[:LOCATION_MAX_LENGTH]
    note = request.POST.get("note", "").strip()[:160]

    copy, created = OwnedCopy.objects.update_or_create(
        user=user,
        movie=movie,
        format=fmt,
        defaults={
            "is_steelbook": is_steelbook,
            "is_collectors": is_collectors,
            "location": location,
            "note": note,
        },
    )

    raw_barcode = request.POST.get("barcode", "").strip()
    product_title = request.POST.get("product_title", "").strip()[:255]
    source = request.POST.get("barcode_source", "").strip()[:20] or "user"
    saved_barcode = ""
    if raw_barcode:
        mapping = barcodes.record_barcode_mapping(
            raw_barcode,
            movie,
            detected_format=fmt,
            is_steelbook=is_steelbook,
            is_collectors=is_collectors,
            product_title=product_title or movie.title,
            source=source,
        )
        if mapping is not None:
            saved_barcode = mapping.barcode

    if not request.headers.get("HX-Request"):
        return _safe_redirect(request, reverse("lists:collection"))

    context = {
        "movie": movie,
        "copy": copy,
        "created": created,
        "saved_barcode": saved_barcode,
        "error": "",
    }
    return _private_no_store(render(request, "lists/_collection_added.html", context))
