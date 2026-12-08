"""Personal watch diary, list bookmarks, list cloning/forking, and public list discovery."""

from typing import cast
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Sum
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils.cache import patch_cache_control
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from thelist.accounts.models import User
from thelist.core.params import parse_id
from thelist.core.ratelimit import ratelimit
from thelist.core.site_settings import get_setting
from thelist.lists import access, view_modes
from thelist.lists.models import ListBookmark, ListItem, MovieList, WatchedItem, WatchSession
from thelist.lists.tasks import queue_og

BROWSE_PER_PAGE = 24
DIARY_PER_PAGE = 50
BROWSE_SORTS: tuple[tuple[str, str], ...] = (
    ("updated", "Recently updated"),
    ("newest", "Newest lists"),
    ("most_movies", "Most movies"),
)
VALID_BROWSE_SORTS = frozenset(k for k, _ in BROWSE_SORTS)


def _private_no_store(response: HttpResponse) -> HttpResponse:
    response["X-Robots-Tag"] = "noindex, nofollow"
    patch_cache_control(response, private=True, no_store=True)
    return response


@login_required
@require_GET
def diary(request: HttpRequest) -> HttpResponse:
    """Private chronological Watch Diary and yearly stats across all of a user's checklists."""
    user = cast(User, request.user)
    base = WatchedItem.objects.filter(session__user=user, movie__is_adult=False)
    years = [
        d.year
        for d in base.filter(watched_on__isnull=False).dates("watched_on", "year", order="DESC")
    ]
    raw_year = request.GET.get("year", "").strip()
    selected_year = parse_id(raw_year)
    if selected_year not in years:
        selected_year = None
    scoped = base.filter(watched_on__year=selected_year) if selected_year is not None else base

    # Stats cover the whole selection, not just the page shown.
    stats = scoped.aggregate(
        total=Count("pk"),
        unique=Count("movie", distinct=True),
        minutes=Sum("movie__runtime"),
    )

    # Dated entries newest first, then undated ones (the default for checklists that
    # don't track dates), all in one paginated sequence so every page is bounded.
    entries = (
        scoped.select_related("movie__default_poster", "session__list__owner")
        .defer(*access.HEAVY_MOVIE_FIELDS)
        .order_by(F("watched_on").desc(nulls_last=True), "-created_at", "-pk")
    )
    paginator = Paginator(entries, DIARY_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get("page"))
    page_entries = list(page_obj.object_list)
    dated_entries = [e for e in page_entries if e.watched_on is not None]
    undated_entries = [e for e in page_entries if e.watched_on is None]
    # Hide list titles/links the user may no longer see (made private or unlisted, link
    # regenerated, hidden by moderation).
    for entry in [*dated_entries, *undated_entries]:
        session = entry.session
        entry.list_accessible = access.can_view(  # type: ignore[attr-defined]
            user, session.list, session.via_token
        )

    context = {
        "years": years,
        "selected_year": selected_year,
        "dated_entries": dated_entries,
        "undated_entries": undated_entries,
        "page_obj": page_obj,
        "page_qs": urlencode({"year": selected_year}) if selected_year is not None else "",
        "total_watches": stats["total"],
        "unique_movie_count": stats["unique"],
        "total_runtime_label": view_modes.format_runtime(stats["minutes"] or 0) or "0m",
        "checklist_count": WatchSession.objects.filter(user=user).count(),
    }
    return _private_no_store(render(request, "lists/diary.html", context))


def _toggle_bookmark_for(
    request: HttpRequest, lst: MovieList, share_token: str = ""
) -> HttpResponse:
    user = cast(User, request.user)
    deleted, _counts = ListBookmark.objects.filter(user=user, list=lst).delete()
    is_bookmarked = not deleted
    if is_bookmarked:
        # ON CONFLICT DO NOTHING: a double click's second request finds the row made.
        ListBookmark.objects.bulk_create(
            [ListBookmark(user=user, list=lst, via_token=share_token)], ignore_conflicts=True
        )
    if not request.headers.get("HX-Request"):
        return HttpResponseRedirect(lst.canonical_url())
    context = {
        "list": lst,
        "is_bookmarked": is_bookmarked,
        "share_token": share_token,
    }
    return render(request, "lists/_bookmark_btn.html", context)


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def toggle_bookmark(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_list_by_short_id(request.user, short_id)
    return _toggle_bookmark_for(request, lst)


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def toggle_bookmark_shared(request: HttpRequest, token: str) -> HttpResponse:
    lst = access.get_list_by_token(request.user, token)
    return _toggle_bookmark_for(request, lst, share_token=token)


def _clone_for(request: HttpRequest, source: MovieList) -> HttpResponse:
    if access.is_moderated(source):  # the owner may still see it; a copy would undo the hide
        raise Http404
    user = cast(User, request.user)
    limit = int(get_setting("lists.max_per_user"))
    is_own = source.owner_id == user.pk
    new_title = f"{source.title[:112]} (copy)" if is_own else source.title[:120]
    if is_own:
        new_desc = source.description
    else:
        attrib = _("Cloned from “%(title)s” by %(name)s.") % {
            "title": source.title,
            "name": source.owner.public_name,
        }
        new_desc = f"{source.description}\n\n{attrib}".strip()[:2000]

    visible_source_items = list(access.visible_items(source))
    with transaction.atomic():
        owner = User.objects.select_for_update().get(pk=user.pk)
        if MovieList.objects.filter(owner=owner).count() >= limit:
            messages.error(request, _("You can have at most %(n)d lists.") % {"n": limit})
            return HttpResponseRedirect(source.canonical_url())
        cloned = MovieList.objects.create(
            owner=owner,
            title=new_title,
            description=new_desc,
            visibility=MovieList.Visibility.PRIVATE,
            accent=source.accent,
        )
        ListItem.objects.bulk_create(
            [
                ListItem(
                    list=cloned,
                    movie=it.movie,
                    position=idx,
                    note=it.note if is_own else "",
                    poster=it.poster,
                )
                for idx, it in enumerate(visible_source_items)
            ]
        )
    queue_og(cloned)
    messages.success(request, _("Cloned list into your private lists."))
    return HttpResponseRedirect(cloned.get_absolute_url() + "edit/")


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def clone_list(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    source = access.get_list_by_short_id(request.user, short_id)
    return _clone_for(request, source)


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def clone_list_shared(request: HttpRequest, token: str) -> HttpResponse:
    source = access.get_list_by_token(request.user, token)
    return _clone_for(request, source)


@require_GET
@ratelimit("browse", "ratelimit.browse")  # anonymous, uncached, full-text over all lists
def browse(request: HttpRequest) -> HttpResponse:
    """Paginated search & discovery across all public, unmoderated lists."""
    q = request.GET.get("q", "").strip()[:100]
    genre = request.GET.get("genre", "").strip()[:40]
    sort = request.GET.get("sort", "updated")
    if sort not in VALID_BROWSE_SORTS:
        sort = "updated"

    qs = access.public_lists()
    if q:
        qs = qs.filter(
            Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(owner__display_name__icontains=q)
        )
    if genre:
        has_genre = ListItem.objects.filter(
            list=OuterRef("pk"),
            movie__is_adult=False,
            movie__genres__contains=[genre],
        )
        qs = qs.filter(Exists(has_genre))

    qs = access.with_cards(qs)
    if sort == "newest":
        qs = qs.order_by("-created_at", "-pk")
    elif sort == "most_movies":
        qs = qs.order_by(F("movie_count").desc(), "-updated_at")
    else:
        qs = qs.order_by("-updated_at", "-pk")

    paginator = Paginator(qs, BROWSE_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get("page"))

    base_params: dict[str, str] = {}
    if q:
        base_params["q"] = q
    if genre:
        base_params["genre"] = genre
    if sort != "updated":
        base_params["sort"] = sort
    base_qs = urlencode(base_params)

    common_genres = [
        "Action",
        "Adventure",
        "Animation",
        "Comedy",
        "Crime",
        "Documentary",
        "Drama",
        "Family",
        "Fantasy",
        "History",
        "Horror",
        "Music",
        "Mystery",
        "Romance",
        "Science Fiction",
        "Thriller",
        "War",
        "Western",
    ]
    context = {
        "page_obj": page_obj,
        "lists": page_obj.object_list,
        "q": q,
        "genre": genre,
        "sort": sort,
        "sort_options": BROWSE_SORTS,
        "genres": common_genres,
        "base_qs": base_qs,
    }
    response = render(request, "lists/browse.html", context)
    if request.user.is_authenticated:
        patch_cache_control(response, private=True)
    return response
