"""The one place that decides who may see a list (spec §9, §4).

Private lists are the owner's alone; everyone else gets the same 404 as for a list that
does not exist. Views, feeds, sitemaps and pages must go through these functions.
"""

import re
import secrets
from typing import Any

from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q, QuerySet
from django.db.models.functions import Lower
from django.http import Http404
from django.utils.translation import gettext_lazy as _

from thelist.catalog import mdblist
from thelist.lists.models import ListItem, MovieList

V = MovieList.Visibility


def _is_owner(user: Any, lst: MovieList) -> bool:
    return bool(user is not None and user.is_authenticated and lst.owner_id == user.pk)


# Lists hidden by moderation, or owned by a suspended user, are visible to nobody but
# their owner (spec §11).
UNMODERATED = Q(hidden_at__isnull=True, owner__suspended_at__isnull=True)


def _moderated(lst: MovieList) -> bool:
    return lst.hidden_at is not None or lst.owner.suspended_at is not None


def is_moderated(lst: MovieList) -> bool:
    """Hidden by a moderator, or owned by a suspended user."""
    return _moderated(lst)


# secrets.token_urlsafe(16): 22 URL-safe characters. Anything else can't be a share token,
# and is refused before it reaches compare_digest (ASCII only) or Postgres (no NUL).
SHARE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _valid_token(token: str | None) -> bool:
    return bool(token) and SHARE_TOKEN_RE.fullmatch(token or "") is not None


def public_lists() -> QuerySet[MovieList]:
    return MovieList.objects.filter(UNMODERATED, visibility=V.PUBLIC).order_by("-updated_at")


def matches_share_token(lst: MovieList, token: str = "") -> bool:
    """Whether ``token`` is ``lst``'s current unlisted share link."""
    return (
        lst.visibility == V.UNLISTED
        and _valid_token(token)
        and secrets.compare_digest(str(token), lst.share_token)
    )


def can_view(user: Any, lst: MovieList, token: str = "") -> bool:
    """Whether ``user`` may see ``lst`` now, having presented ``token`` (or none).

    For links remembered on the user's behalf (bookmarks, watch checklists): an unlisted
    list counts only with its *current* share token, so regenerating the token revokes
    them, and a list that was public when remembered is not revealed once it is unlisted.
    """
    if _is_owner(user, lst):
        return True
    if _moderated(lst):
        return False
    if lst.visibility == V.PUBLIC:
        return True
    return matches_share_token(lst, token)


def can_have_preview(lst: MovieList) -> bool:
    """Whether the list may have a link-preview image at all."""
    return lst.visibility != V.PRIVATE and not _moderated(lst)


def get_list_by_short_id(user: Any, short_id: str) -> MovieList:
    """``/l/<slug>-<short_id>/``: public lists for anyone, any list for its owner."""
    lst = (
        MovieList.objects.select_related("owner", "cover_poster").filter(short_id=short_id).first()
    )
    if lst is None:
        raise Http404
    if not _is_owner(user, lst) and (lst.visibility != V.PUBLIC or _moderated(lst)):
        raise Http404
    return lst


def get_list_by_token(user: Any, token: str) -> MovieList:
    """``/u/<token>/``: anyone with the link, unless the list is private."""
    if not _valid_token(token):
        raise Http404
    lst = (
        MovieList.objects.select_related("owner", "cover_poster").filter(share_token=token).first()
    )
    if lst is None:
        raise Http404
    if not _is_owner(user, lst) and (lst.visibility == V.PRIVATE or _moderated(lst)):
        raise Http404
    return lst


def get_owned_list(user: Any, short_id: str) -> MovieList:
    lst = MovieList.objects.filter(short_id=short_id).first()
    if lst is None or not _is_owner(user, lst):
        raise Http404
    return lst


SORT_OPTIONS: tuple[tuple[str, Any], ...] = (
    ("custom", _("Custom order")),
    ("title_asc", _("Title (A-Z)")),
    ("title_desc", _("Title (Z-A)")),
    ("year_desc", _("Release date (newest)")),
    ("year_asc", _("Release date (oldest)")),
    ("added_desc", _("Recently added")),
    ("runtime_desc", _("Longest runtime")),
)
# MDBList score sorts: offered only while an MDBList key is configured.
SCORE_SORT_OPTIONS: tuple[tuple[str, Any], ...] = (
    ("rt_critic_desc", _("Rotten Tomatoes (critics)")),
    ("rt_audience_desc", _("Rotten Tomatoes (audience)")),
    ("imdb_desc", _("IMDb rating")),
    ("metacritic_desc", _("Metacritic")),
)
SCORE_SORT_FIELDS = {
    "rt_critic_desc": "movie__scores__rt_critic",
    "rt_audience_desc": "movie__scores__rt_audience",
    "imdb_desc": "movie__scores__imdb_rating",
    "metacritic_desc": "movie__scores__metacritic",
}
SCORE_SORTS = frozenset(SCORE_SORT_FIELDS)
VALID_SORTS = frozenset(key for key, _ in SORT_OPTIONS)

VIEW_OPTIONS: tuple[tuple[str, Any], ...] = (
    ("standard", _("Standard")),
    ("condensed", _("Condensed")),
    ("posters", _("Posters")),
    ("table", _("Table")),
    ("grouped", _("Grouped")),
)
VALID_VIEWS = frozenset(key for key, _ in VIEW_OPTIONS)
# Legacy view names mapped to their replacement so old links and cookies keep working.
VIEW_ALIASES: dict[str, str] = {"expanded": "standard"}
LIST_VIEW_COOKIE = "tl_list_view"
LIST_VIEW_COOKIE_MAX_AGE = 365 * 24 * 3600


def sort_options() -> tuple[tuple[str, Any], ...]:
    return SORT_OPTIONS + SCORE_SORT_OPTIONS if mdblist.enabled() else SORT_OPTIONS


def clean_sort(value: str | None) -> str:
    if value in VALID_SORTS or (value in SCORE_SORTS and mdblist.enabled()):
        return str(value)
    return "custom"


def normalize_view(value: str | None) -> str | None:
    if value is None:
        return None
    mapped = VIEW_ALIASES.get(value, value)
    return mapped if mapped in VALID_VIEWS else None


def clean_view(value: str | None) -> str:
    return normalize_view(value) or "standard"


# Large JSON only the movie page reads: the raw TMDB payload (tens of KB a movie) and
# per-country streaming data. Loading them for every item made long lists slow to render.
HEAVY_MOVIE_FIELDS = ("movie__raw", "movie__watch_providers")


def visible_items(lst: MovieList, sort: str = "custom") -> QuerySet[ListItem]:
    """Items to show: adult titles are hidden everywhere (spec §10)."""
    qs = (
        lst.items.filter(movie__is_adult=False)
        .select_related("movie__default_poster", "movie__scores", "poster")
        .defer(*HEAVY_MOVIE_FIELDS)
    )
    sort = clean_sort(sort)
    if sort in SCORE_SORT_FIELDS:
        return qs.order_by(F(SCORE_SORT_FIELDS[sort]).desc(nulls_last=True), "position", "pk")
    if sort == "title_asc":
        return qs.order_by(Lower("movie__title"), "position", "pk")
    if sort == "title_desc":
        return qs.order_by(Lower("movie__title").desc(), "position", "pk")
    if sort == "year_desc":
        return qs.order_by(F("movie__release_date").desc(nulls_last=True), "position", "pk")
    if sort == "year_asc":
        return qs.order_by(F("movie__release_date").asc(nulls_last=True), "position", "pk")
    if sort == "added_desc":
        return qs.order_by("-added_at", "position", "pk")
    if sort == "runtime_desc":
        return qs.order_by(F("movie__runtime").desc(nulls_last=True), "position", "pk")
    return qs


def with_cards(lists: QuerySet[MovieList], posters: int = 4) -> QuerySet[MovieList]:
    """Add what a list card shows: ``movie_count`` and ``preview_items`` (first posters)."""
    preview = (
        ListItem.objects.filter(movie__is_adult=False)
        .select_related("movie__default_poster", "poster")
        .defer(*HEAVY_MOVIE_FIELDS)
        .order_by("position", "pk")
    )[:posters]
    return (
        lists.select_related("owner")
        .annotate(movie_count=Count("items", filter=Q(items__movie__is_adult=False)))
        .prefetch_related(Prefetch("items", queryset=preview, to_attr="preview_items"))
    )


def public_lists_with(movie_id: int) -> QuerySet[MovieList]:
    # Exists, not a join filter: a join would also narrow with_cards' movie_count to 1.
    has_movie = ListItem.objects.filter(list=OuterRef("pk"), movie_id=movie_id)
    return public_lists().filter(Exists(has_movie))
