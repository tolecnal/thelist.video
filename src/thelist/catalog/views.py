from typing import Any

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponsePermanentRedirect,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, render
from django.utils.cache import patch_cache_control, patch_vary_headers
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from thelist.catalog.availability import where_to_watch
from thelist.catalog.importer import AdultTitleRejected, import_movie
from thelist.catalog.models import Movie, Poster
from thelist.catalog.regions import region_for
from thelist.catalog.scores import scores_context
from thelist.catalog.search import search_movies
from thelist.catalog.tasks import queue_thumbs
from thelist.catalog.templatetags.posters import poster_context, thumb_context
from thelist.catalog.thumbs import thumb_failed
from thelist.catalog.tmdb import TmdbError, TmdbNotFound
from thelist.core.params import parse_tmdb_id
from thelist.core.ratelimit import ratelimit
from thelist.core.responses import unavailable
from thelist.lists import access, collection_views

MOVIE_LISTS = 12
BUSY = _("TMDB is busy right now. Please try again in a moment.")


def _is_htmx(request: HttpRequest) -> bool:
    return bool(request.headers.get("HX-Request")) and not request.headers.get(
        "HX-History-Restore-Request"
    )


@login_required
@ratelimit("search", "ratelimit.search")
def search(request: HttpRequest) -> HttpResponse:
    q = request.GET.get("q", "")
    status, error, results = 200, None, []
    reason = ""
    try:
        results = search_movies(q)
        queue_thumbs(results)
    except TmdbError as e:
        status, error, reason = 503, BUSY, str(e)
    has_lists = request.user.lists.exists()  # type: ignore[union-attr]
    context = {"q": q, "results": results, "error": error, "has_lists": has_lists}
    template = "catalog/_results.html" if _is_htmx(request) else "catalog/search.html"
    response = render(request, template, context, status=status)
    patch_vary_headers(response, ["HX-Request", "HX-History-Restore-Request"])
    patch_cache_control(response, private=True, no_store=True)
    return unavailable(response, reason) if status == 503 else response


@login_required
@require_POST
@ratelimit("search", "ratelimit.search")
def import_view(request: HttpRequest) -> HttpResponse:
    tmdb_id = parse_tmdb_id(request.POST.get("tmdb_id", "").strip())
    if tmdb_id is None:
        return HttpResponseBadRequest()
    try:
        movie = import_movie(tmdb_id)
    except (AdultTitleRejected, TmdbNotFound) as e:
        raise Http404 from e
    except TmdbError as e:
        context = {"q": "", "results": [], "error": BUSY}
        return unavailable(render(request, "catalog/search.html", context, status=503), str(e))
    return HttpResponseRedirect(movie.get_absolute_url())


def _movie_credits_and_rating(movie: Movie) -> dict[str, Any]:
    raw: dict[str, Any] = movie.raw if isinstance(movie.raw, dict) else {}
    vote_avg = raw.get("vote_average")
    raw_votes = raw.get("vote_count") or 0
    try:
        vote_count = int(raw_votes)
    except ValueError, TypeError:
        vote_count = 0
    try:
        rating = f"{float(vote_avg):.1f}" if vote_avg and vote_count else ""
    except ValueError, TypeError:
        rating = ""
    raw_credits = raw.get("credits")
    credits: dict[str, Any] = raw_credits if isinstance(raw_credits, dict) else {}
    raw_crew = credits.get("crew")
    crew: list[Any] = raw_crew if isinstance(raw_crew, list) else []
    raw_cast = credits.get("cast")
    cast_raw: list[Any] = raw_cast if isinstance(raw_cast, list) else []
    directors: list[str] = []
    for member in crew:
        if isinstance(member, dict) and member.get("job") == "Director" and member.get("name"):
            name = str(member["name"])
            if name not in directors:
                directors.append(name)
            if len(directors) >= 3:
                break
    cast_members: list[dict[str, str]] = []
    for member in cast_raw:
        if isinstance(member, dict) and member.get("name"):
            cast_members.append(
                {
                    "name": str(member["name"]),
                    "character": str(member.get("character") or ""),
                }
            )
            if len(cast_members) >= 6:
                break
    return {
        "tmdb_rating": rating,
        "tmdb_votes": vote_count,
        "directors": directors,
        "cast_members": cast_members,
    }


def _personal_watch_history(request: HttpRequest, movie: Movie) -> list[Any]:
    if not request.user.is_authenticated:
        return []
    from thelist.lists.models import WatchedItem

    entries = list(
        WatchedItem.objects.filter(session__user_id=request.user.pk, movie=movie)
        .select_related("session__list__owner")
        .order_by("-watched_on", "-created_at", "-pk")[:20]
    )
    for entry in entries:
        session = entry.session
        entry.list_accessible = access.can_view(  # type: ignore[attr-defined]
            request.user, session.list, session.via_token
        )
    return entries


def movie_detail(request: HttpRequest, tmdb_id: int, slug: str) -> HttpResponse:
    movie = get_object_or_404(
        Movie.objects.visible().select_related("default_poster", "scores"), tmdb_id=tmdb_id
    )
    if slug != movie.slug:
        return HttpResponsePermanentRedirect(movie.get_absolute_url())
    hours, minutes = divmod(movie.runtime or 0, 60)
    context = {
        "movie": movie,
        "hours": hours,
        "minutes": minutes,
        "og_url": request.build_absolute_uri(movie.get_absolute_url()),
        "og_image": _og_image(request, movie),
        "lists": access.with_cards(access.public_lists_with(movie.pk))[:MOVIE_LISTS],
        "add_menu": _add_menu(request, movie),
        "watch_history": _personal_watch_history(request, movie),
        **collection_views.movie_owned_context(request.user, movie),
        **_movie_credits_and_rating(movie),
        **scores_context(movie),
        "watch": where_to_watch(movie, region_for(request.user)),
    }
    response = render(request, "catalog/movie.html", context)
    if request.user.is_authenticated:
        patch_cache_control(response, private=True, no_store=True)
    return response


def _og_image(request: HttpRequest, movie: Movie) -> str:
    poster = movie.default_poster
    if poster is None or poster.status != Poster.Status.READY:
        return ""
    jpg = poster.files.get("jpg") or {}
    name = jpg.get("500") or jpg.get("342") or jpg.get("185") or next(iter(jpg.values()), "")
    return request.build_absolute_uri(settings.MEDIA_URL + name) if name else ""


@ratelimit("poll", "ratelimit.poll", quiet=True)
def poster_fragment(request: HttpRequest, poster_id: int) -> HttpResponse:
    """One poster's markup, for a placeholder that asks whether its poster is ready yet."""
    poster = get_object_or_404(Poster, pk=poster_id, movie__is_adult=False)
    try:
        width = min(780, max(16, int(request.GET.get("w", "92"))))
        polls = max(0, int(request.GET.get("n", "1")))
    except ValueError:
        return HttpResponseBadRequest()
    alt = request.GET.get("alt", "")[:200]
    context = poster_context(poster, width, alt, polls)
    response = render(request, "catalog/_poster.html", context)
    if context.get("poll_url"):
        patch_cache_control(response, no_store=True)
    return response


@ratelimit("poll", "ratelimit.poll", quiet=True)
def thumb_fragment(request: HttpRequest, tmdb_id: int) -> HttpResponse:
    """A search thumbnail's markup, for a placeholder that asks whether it is stored yet.
    Never queues anything: only a search, with TMDB's own poster path, does."""
    try:
        width = min(154, max(16, int(request.GET.get("w", "64"))))
        polls = max(0, int(request.GET.get("n", "1")))
    except ValueError:
        return HttpResponseBadRequest()
    context = thumb_context(tmdb_id, width, polls, pending=not thumb_failed(tmdb_id))
    response = render(request, "catalog/_poster.html", context)
    if context.get("poll_url"):
        patch_cache_control(response, no_store=True)
    return response


def _add_menu(request: HttpRequest, movie: Movie) -> dict[str, Any] | None:
    """The add-to-lists menu on a movie page, for a signed-in user with lists."""
    if not request.user.is_authenticated:
        return None
    from thelist.lists.item_views import add_menu_context

    context = add_menu_context(request.user, movie.tmdb_id)
    context["lists"] = list(context["lists"])  # one query, reused by the template
    return context if context["lists"] else None
