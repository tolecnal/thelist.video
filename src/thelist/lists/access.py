"""The one place that decides who may see a list (spec §9, §4).

Private lists are the owner's alone; everyone else gets the same 404 as for a list that
does not exist. Views, feeds, sitemaps and pages must go through these functions.
"""

from typing import Any

from django.db.models import Count, Exists, OuterRef, Prefetch, Q, QuerySet
from django.http import Http404

from thelist.lists.models import ListItem, MovieList

V = MovieList.Visibility


def _is_owner(user: Any, lst: MovieList) -> bool:
    return bool(user is not None and user.is_authenticated and lst.owner_id == user.pk)


# Lists hidden by moderation, or owned by a suspended user, are visible to nobody but
# their owner (spec §11).
UNMODERATED = Q(hidden_at__isnull=True, owner__suspended_at__isnull=True)


def _moderated(lst: MovieList) -> bool:
    return lst.hidden_at is not None or lst.owner.suspended_at is not None


def public_lists() -> QuerySet[MovieList]:
    return MovieList.objects.filter(UNMODERATED, visibility=V.PUBLIC).order_by("-updated_at")


def can_have_preview(lst: MovieList) -> bool:
    """Whether the list may have a link-preview image at all."""
    return lst.visibility != V.PRIVATE and not _moderated(lst)


def get_list_by_short_id(user: Any, short_id: str) -> MovieList:
    """``/l/<slug>-<short_id>/``: public lists for anyone, any list for its owner."""
    lst = MovieList.objects.select_related("owner").filter(short_id=short_id).first()
    if lst is None:
        raise Http404
    if not _is_owner(user, lst) and (lst.visibility != V.PUBLIC or _moderated(lst)):
        raise Http404
    return lst


def get_list_by_token(user: Any, token: str) -> MovieList:
    """``/u/<token>/``: anyone with the link, unless the list is private."""
    lst = MovieList.objects.select_related("owner").filter(share_token=token).first()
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


def visible_items(lst: MovieList) -> QuerySet[ListItem]:
    """Items to show: adult titles are hidden everywhere (spec §10)."""
    return lst.items.filter(movie__is_adult=False).select_related("movie__default_poster", "poster")


def with_cards(lists: QuerySet[MovieList], posters: int = 3) -> QuerySet[MovieList]:
    """Add what a list card shows: ``movie_count`` and ``preview_items`` (first posters)."""
    preview = (
        ListItem.objects.filter(movie__is_adult=False)
        .select_related("movie__default_poster", "poster")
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
