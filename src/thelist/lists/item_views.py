"""List editor actions on items. Every endpoint is owner-only (404 for anyone else)."""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Exists, Max, OuterRef, Q
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from thelist.catalog.importer import AdultTitleRejected, import_movie
from thelist.catalog.models import Movie, Poster
from thelist.catalog.search import search_movies
from thelist.catalog.tasks import ensure_posters, queue_thumbs
from thelist.catalog.tmdb import TmdbError, TmdbNotFound
from thelist.core.params import parse_id, parse_tmdb_id
from thelist.core.ratelimit import ratelimit
from thelist.core.responses import unavailable
from thelist.core.site_settings import get_setting
from thelist.lists import access, collection_views, view_modes, watch_views
from thelist.lists.forms import NoteForm
from thelist.lists.models import ListItem, MovieList
from thelist.lists.og import OG_ITEMS
from thelist.lists.tasks import queue_og

BUSY = gettext_lazy("TMDB is busy right now. Please try again in a moment.")


class ListFull(Exception):
    pass


class AlreadyInList(Exception):
    pass


def _touch(lst: MovieList) -> None:
    MovieList.objects.filter(pk=lst.pk).update(updated_at=timezone.now())


def add_movie(lst: MovieList, movie: Movie) -> ListItem:
    """Append ``movie`` to the end of ``lst``. Raises ListFull or AlreadyInList."""
    with transaction.atomic():
        # Lock the list so concurrent adds can't both pass the limit or share a position.
        MovieList.objects.select_for_update().get(pk=lst.pk)
        if lst.items.filter(movie=movie).exists():
            raise AlreadyInList
        if lst.items.count() >= int(get_setting("lists.max_items")):
            raise ListFull
        last = lst.items.aggregate(m=Max("position"))["m"]
        try:
            with transaction.atomic():
                item = ListItem.objects.create(
                    list=lst, movie=movie, position=0 if last is None else last + 1
                )
        except IntegrityError as e:
            raise AlreadyInList from e
    _touch(lst)
    return item


def renumber(lst: MovieList) -> None:
    """Make positions 0..n-1 in the current order."""
    items = list(lst.items.all())
    for i, item in enumerate(items):
        item.position = i
    ListItem.objects.bulk_update(items, ["position"])


def _is_htmx(request: HttpRequest) -> bool:
    return bool(request.headers.get("HX-Request"))


def _items_response(
    request: HttpRequest,
    lst: MovieList,
    message: str = "",
    status: int = 200,
    *,
    view_mode: bool = False,
    undo_item: dict[str, Any] | None = None,
) -> HttpResponse:
    list_view = (
        access.clean_view(
            request.POST.get("list_view")
            or request.GET.get("view")
            or request.COOKIES.get(access.LIST_VIEW_COOKIE)
        )
        if view_mode
        else "standard"
    )
    if not _is_htmx(request):
        if view_mode:
            target = lst.canonical_url()
            params: dict[str, str] = {}
            if list_view != "standard":
                params["view"] = list_view
            watch_id = request.POST.get("watch") or request.GET.get("watch") or ""
            if parse_id(watch_id) is not None:
                params["watch"] = watch_id
            if params:
                target = f"{target}?{urlencode(params)}"
        else:
            target = lst.get_absolute_url() + "edit/"
        return HttpResponseRedirect(target)
    items = list(access.visible_items(lst))
    watch_ctx = watch_views.build_watch_context(request, lst, items) if view_mode else {}
    view_modes.attach_display_meta(items)
    collection_views.attach_owned_copies(items, viewer=request.user, lst=lst, editor=not view_mode)
    active_session = watch_ctx.get("active_session")
    context = {
        "list": lst,
        "items": items,
        "editing": not view_mode,
        "view_mode": list_view,
        "list_summary": view_modes.build_list_summary(items, active_session),
        "reorderable": view_mode and list_view != "grouped",
        "partial": True,
        "message": message,
        "undo_item": undo_item,
        "share_token": lst.share_token if lst.visibility == MovieList.Visibility.UNLISTED else "",
        **watch_ctx,
    }
    return render(request, "lists/_items.html", context, status=status)


@login_required
@require_GET
@never_cache
@ratelimit("search", "ratelimit.search")
def search(request: HttpRequest, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    q = request.GET.get("q", "")
    status, error, results = 200, None, []
    reason = ""
    try:
        results = search_movies(q)
        queue_thumbs(results)
    except TmdbError as e:
        status, error, reason = 503, BUSY, str(e)
    in_list = set(lst.items.values_list("movie__tmdb_id", flat=True))
    context = {"list": lst, "q": q, "results": results, "error": error, "in_list": in_list}
    response = render(request, "lists/_add_results.html", context, status=status)
    return unavailable(response, reason) if status == 503 else response


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def add(request: HttpRequest, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    tmdb_id = parse_tmdb_id(request.POST.get("tmdb_id", "").strip())
    if tmdb_id is None:
        return HttpResponseBadRequest()
    outcome = import_and_add(lst, tmdb_id)
    response = _items_response(request, lst, outcome.message, status=outcome.status)
    return unavailable(response, outcome.reason) if outcome.status == 503 else response


@dataclass(frozen=True)
class AddOutcome:
    movie: Movie | None
    in_list: bool  # the movie is in the list now (just added, or already there)
    message: str
    status: int = 200
    reason: str = ""  # why TMDB was unavailable, for the log


def import_and_add(lst: MovieList, tmdb_id: int) -> AddOutcome:
    """Import the movie if needed and append it to ``lst``; shared by every add path."""
    try:
        movie = import_movie(tmdb_id)
    except AdultTitleRejected:
        return AddOutcome(None, False, _("This title can't be added."))
    except TmdbNotFound:
        return AddOutcome(None, False, _("We couldn't find that movie on TMDB."))
    except TmdbError as e:
        return AddOutcome(None, False, str(BUSY), 503, str(e))
    try:
        add_movie(lst, movie)
    except AlreadyInList:
        message = _("%(title)s is already in this list.") % {"title": movie.title}
        return AddOutcome(movie, True, message)
    except ListFull:
        limit = int(get_setting("lists.max_items"))
        return AddOutcome(movie, False, _("A list can hold at most %(n)d movies.") % {"n": limit})
    queue_og(lst)
    return AddOutcome(movie, True, _("Added %(title)s.") % {"title": movie.title})


@login_required
@require_GET
@never_cache  # the signed-in person's own list titles
@ratelimit("poll", "ratelimit.poll")
def my_lists(request: HttpRequest, tmdb_id: int) -> HttpResponse:
    """The signed-in user's lists, each marked with whether it has this movie."""
    return render(request, "lists/_add_menu.html", add_menu_context(request.user, tmdb_id))


def add_menu_context(user: Any, tmdb_id: int) -> dict[str, Any]:
    has_it = ListItem.objects.filter(list=OuterRef("pk"), movie__tmdb_id=tmdb_id)
    lists = (
        MovieList.objects.filter(owner=user)
        .annotate(in_list=Exists(has_it))
        .order_by("-created_at")
    )
    return {"lists": lists, "tmdb_id": tmdb_id}


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def quick_add(request: HttpRequest, short_id: str) -> HttpResponse:
    """Add one movie to one list from the add-to-lists menu; answers with that menu row."""
    lst = access.get_owned_list(request.user, short_id)
    tmdb_id = parse_tmdb_id(request.POST.get("tmdb_id", "").strip())
    if tmdb_id is None:
        return HttpResponseBadRequest()
    outcome = import_and_add(lst, tmdb_id)
    if not _is_htmx(request):
        level = messages.SUCCESS if outcome.in_list else messages.ERROR
        messages.add_message(request, level, outcome.message)
        target = outcome.movie.get_absolute_url() if outcome.movie else reverse("catalog:search")
        return HttpResponseRedirect(target)
    error = "" if outcome.in_list else outcome.message
    context = {"list": lst, "tmdb_id": tmdb_id, "in_list": outcome.in_list, "error": error}
    response = render(request, "lists/_add_menu_row.html", context, status=outcome.status)
    return unavailable(response, outcome.reason) if outcome.status == 503 else response


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def remove(request: HttpRequest, short_id: str, item_id: int) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    with transaction.atomic():
        MovieList.objects.select_for_update().get(pk=lst.pk)
        item = get_object_or_404(ListItem.objects.select_related("movie"), pk=item_id, list=lst)
        undo_item = {
            "tmdb_id": item.movie.tmdb_id,
            "title": item.movie.title,
            "note": item.note,
            "poster_id": item.poster_id or "",
            "position": item.position,
        }
        item.delete()
        renumber(lst)
    _touch(lst)
    queue_og(lst)
    return _items_response(
        request,
        lst,
        _("Removed %(title)s.") % {"title": item.movie.title},
        undo_item=undo_item,
    )


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def restore(request: HttpRequest, short_id: str) -> HttpResponse:
    """Undo a removal: re-insert the movie with its previous note, poster, and position."""
    lst = access.get_owned_list(request.user, short_id)
    tmdb_id = parse_tmdb_id(request.POST.get("tmdb_id", "").strip())
    if tmdb_id is None:
        return HttpResponseBadRequest()
    movie = Movie.objects.visible().filter(tmdb_id=tmdb_id).first()
    if movie is None:
        raise Http404
    note_val = request.POST.get("note", "")[:500]
    raw_pos = request.POST.get("position", "").strip()
    want_pos = int(raw_pos) if _is_id(raw_pos) else None
    raw_poster = request.POST.get("poster_id", "").strip()
    poster = (
        Poster.objects.filter(pk=int(raw_poster), movie=movie).first()
        if _is_id(raw_poster)
        else None
    )
    with transaction.atomic():
        MovieList.objects.select_for_update().get(pk=lst.pk)
        if lst.items.filter(movie=movie).exists():
            return _items_response(
                request, lst, _("%(title)s is already in this list.") % {"title": movie.title}
            )
        if lst.items.count() >= int(get_setting("lists.max_items")):
            limit = int(get_setting("lists.max_items"))
            return _items_response(
                request, lst, _("A list can hold at most %(n)d movies.") % {"n": limit}
            )
        existing = list(lst.items.all())
        pos = len(existing) if want_pos is None else min(want_pos, len(existing))
        created = ListItem.objects.create(
            list=lst, movie=movie, position=pos, note=note_val, poster=poster
        )
        ordered = [*existing[:pos], created, *existing[pos:]]
        _save_order(ordered)
    _touch(lst)
    queue_og(lst)
    return _items_response(request, lst, _("Restored %(title)s.") % {"title": movie.title})


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def note(request: HttpRequest, short_id: str, item_id: int) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    item = get_object_or_404(
        ListItem.objects.select_related("movie__default_poster", "poster"), pk=item_id, list=lst
    )
    form = NoteForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest(_("A note can be at most 500 characters."))
    item.note = form.cleaned_data["note"]
    item.save(update_fields=["note"])
    _touch(lst)
    if not _is_htmx(request):
        return HttpResponseRedirect(lst.get_absolute_url() + "edit/")
    collection_views.attach_owned_copies([item], viewer=request.user, lst=lst, editor=True)
    return render(request, "lists/_item.html", {"list": lst, "item": item, "editing": True})


def _is_id(value: str) -> bool:
    """ASCII digits only, and few enough to fit a database id (see core.params)."""
    return parse_id(value) is not None


def _ordered_ids(raw: list[str]) -> list[int] | None:
    if not raw or not all(_is_id(v) for v in raw):
        return None
    ids = [int(v) for v in raw]
    return ids if len(set(ids)) == len(ids) else None


def _save_order(items: list[ListItem]) -> None:
    for i, item in enumerate(items):
        item.position = i
    ListItem.objects.bulk_update(items, ["position"])


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def order(request: HttpRequest, short_id: str) -> HttpResponse:
    """Set the whole order at once. The ids must be exactly this list's items."""
    lst = access.get_owned_list(request.user, short_id)
    ids = _ordered_ids(request.POST.getlist("item"))
    if ids is None:
        return HttpResponseBadRequest()
    with transaction.atomic():
        MovieList.objects.select_for_update().get(pk=lst.pk)
        items = lst.items.select_related("movie").defer(*access.HEAVY_MOVIE_FIELDS).in_bulk()
        # The editor only shows visible items; hidden (adult-flagged) ones keep their
        # relative order at the end.
        hidden = [i for i in lst.items.filter(movie__is_adult=True)]
        if set(ids) != set(items) - {h.pk for h in hidden}:
            return HttpResponseBadRequest()
        _save_order([items[i] for i in ids] + hidden)
    _touch(lst)
    queue_og(lst)
    view_mode = request.POST.get("mode") == "view"
    msg = _("Custom order saved.") if view_mode else ""
    return _items_response(request, lst, msg, view_mode=view_mode)


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def move(request: HttpRequest, short_id: str, item_id: int) -> HttpResponse:
    """Keyboard-friendly reordering: swap an item with its neighbour."""
    lst = access.get_owned_list(request.user, short_id)
    step = {"up": -1, "down": 1}.get(request.POST.get("direction", ""))
    if step is None:
        return HttpResponseBadRequest()
    with transaction.atomic():
        MovieList.objects.select_for_update().get(pk=lst.pk)
        visible = list(lst.items.filter(movie__is_adult=False))
        hidden = list(lst.items.filter(movie__is_adult=True))
        index = next((i for i, it in enumerate(visible) if it.pk == item_id), None)
        if index is None:
            raise Http404
        target = index + step
        if 0 <= target < len(visible):
            visible[index], visible[target] = visible[target], visible[index]
        _save_order(visible + hidden)
    _touch(lst)
    queue_og(lst)
    view_mode = request.POST.get("mode") == "view"
    msg = _("Custom order saved.") if view_mode else ""
    return _items_response(request, lst, msg, view_mode=view_mode)


PICKER_MAX = 60


def _picker_item(request: HttpRequest, short_id: str, item_id: int) -> tuple[MovieList, ListItem]:
    lst = access.get_owned_list(request.user, short_id)
    item = get_object_or_404(
        ListItem.objects.select_related("movie__default_poster", "poster"), pk=item_id, list=lst
    )
    return lst, item


def _picker_options(item: ListItem) -> list[Poster]:
    return list(
        item.movie.posters.exclude(status=Poster.Status.FAILED)
        .filter(Q(tmdb_removed=False) | Q(pk=item.poster_id))
        .order_by("-vote_average", "pk")[:PICKER_MAX]
    )


def _picker(
    request: HttpRequest, lst: MovieList, item: ListItem, options: list[Poster] | None = None
) -> HttpResponse:
    options = _picker_options(item) if options is None else options
    context = {
        "list": lst,
        "item": item,
        "options": options,
        "pending": any(p.status == Poster.Status.PENDING for p in options),
    }
    return render(request, "lists/_poster_picker.html", context)


@never_cache
@ratelimit("search", "ratelimit.search")
def _open_picker(request: HttpRequest, short_id: str, item_id: int) -> HttpResponse:
    lst, item = _picker_item(request, short_id, item_id)
    options = _picker_options(item)
    ensure_posters(options)
    return _picker(request, lst, item, options)


@ratelimit("write", "ratelimit.write")
def _choose_poster(request: HttpRequest, short_id: str, item_id: int) -> HttpResponse:
    lst, item = _picker_item(request, short_id, item_id)
    value = request.POST.get("poster", "")
    if value == "default":
        item.poster = None
    else:
        chosen = (
            item.movie.posters.filter(pk=int(value), status=Poster.Status.READY).first()
            if _is_id(value)
            else None
        )
        if chosen is None:
            return HttpResponseBadRequest()
        item.poster = chosen
    item.save(update_fields=["poster"])
    _touch(lst)
    if lst.items.filter(position__lt=item.position).count() < OG_ITEMS:
        queue_og(lst)
    if not _is_htmx(request):
        return HttpResponseRedirect(lst.get_absolute_url() + "edit/")
    # The picker's dialog goes away with the swapped item: send focus back to its opener.
    collection_views.attach_owned_copies([item], viewer=request.user, lst=lst, editor=True)
    context = {"list": lst, "item": item, "editing": True, "focus_poster": True}
    return render(request, "lists/_item.html", context)


@never_cache
@ratelimit("poll", "ratelimit.poll", quiet=True)
def _poll_picker(request: HttpRequest, short_id: str, item_id: int) -> HttpResponse:
    return _picker(request, *_picker_item(request, short_id, item_id))


@login_required
@require_http_methods(["GET", "POST"])
def posters(request: HttpRequest, short_id: str, item_id: int) -> HttpResponse:
    """GET: the poster grid for one item (``?poll=1`` re-polls while posters download,
    without queueing downloads again). POST: choose one, or ``default``."""
    if request.method == "POST":
        return _choose_poster(request, short_id, item_id)
    if "poll" in request.GET:
        return _poll_picker(request, short_id, item_id)
    return _open_picker(request, short_id, item_id)
