"""Personal physical & digital movie collection (OwnedCopy) and badge helpers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any, cast
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Max, Q
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from thelist.accounts.models import User
from thelist.catalog.models import Movie
from thelist.core.ratelimit import ratelimit
from thelist.lists import access
from thelist.lists.models import MovieList, OwnedCopy

COLLECTION_PER_PAGE = 40
FORMAT_RANK: dict[str, int] = {code: idx for idx, code in enumerate(OwnedCopy.FORMAT_ORDER)}
FORMAT_CHOICES: tuple[tuple[str, str], ...] = tuple(
    (code, str(OwnedCopy.Format(code).label)) for code in OwnedCopy.FORMAT_ORDER
)
VALID_FORMATS: frozenset[str] = frozenset(OwnedCopy.FORMAT_ORDER)
VALID_SPECIALS: frozenset[str] = frozenset({"steelbook", "collectors"})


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

    selected_format = request.GET.get("format", "").strip()
    if selected_format not in VALID_FORMATS:
        selected_format = ""
    selected_special = request.GET.get("special", "").strip()
    if selected_special not in VALID_SPECIALS:
        selected_special = ""
    q = request.GET.get("q", "").strip()[:100]

    scoped = base
    if selected_format:
        scoped = scoped.filter(format=selected_format)
    if selected_special == "steelbook":
        scoped = scoped.filter(is_steelbook=True)
    elif selected_special == "collectors":
        scoped = scoped.filter(is_collectors=True)
    if q:
        scoped = scoped.filter(
            Q(movie__title__icontains=q)
            | Q(movie__original_title__icontains=q)
            | Q(note__icontains=q)
        )

    # Paginate by distinct movie (newest activity first), then hydrate all matching copies.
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
    filter_params: dict[str, str] = {}
    if selected_format:
        filter_params["format"] = selected_format
    if selected_special:
        filter_params["special"] = selected_special
    if q:
        filter_params["q"] = q

    context = {
        "entries": entries,
        "page_obj": page_obj,
        "page_qs": urlencode(filter_params),
        "selected_format": selected_format,
        "selected_special": selected_special,
        "q": q,
        "has_filters": bool(filter_params),
        "format_filters": format_filters,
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
        raw_item_id = request.POST.get("item_id", "").strip()
        item_id = int(raw_item_id) if raw_item_id.isdigit() else None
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
    copy.note = request.POST.get("note", "").strip()[:160]
    copy.save(update_fields=["is_steelbook", "is_collectors", "note", "updated_at"])

    if not request.headers.get("HX-Request"):
        return _safe_redirect(request, movie.get_absolute_url())
    ctx = movie_owned_context(user, movie)
    ctx["saved_format"] = fmt
    return _private_no_store(render(request, "lists/_owned_panel.html", ctx))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def remove_copy(request: HttpRequest, copy_id: int) -> HttpResponse:
    """Remove a specific OwnedCopy belonging to the signed-in user."""
    user = cast(User, request.user)
    copy = get_object_or_404(OwnedCopy, pk=copy_id, user=user)
    copy.delete()
    return _safe_redirect(request, reverse("lists:collection"))
