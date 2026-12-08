"""Private watch checklists for movie lists (supports multiple annual/repeat runs)."""

from datetime import date
from typing import Any, cast
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from thelist.accounts.models import User
from thelist.core.params import parse_id
from thelist.core.ratelimit import ratelimit
from thelist.lists import access
from thelist.lists.models import ListItem, MovieList, WatchedItem, WatchSession

MAX_SESSIONS_PER_LIST = 50
VALID_WATCH_LAYOUTS = frozenset({"default", "inline", "card"})


def _list_for_viewer(request: HttpRequest, short_id: str) -> MovieList:
    token = request.POST.get("share_token", "").strip()
    if token:
        lst = access.get_list_by_token(request.user, token)
        if lst.short_id != short_id:
            raise Http404
        return lst
    return access.get_list_by_short_id(request.user, short_id)


def _own_session(request: HttpRequest, session_id: int) -> WatchSession:
    """The user's checklist, while they may still see its list.

    A share token posted with the request counts too, and is remembered when it is the
    list's current one (so a regenerated link, once presented again, restores the list on
    the user's home page and diary).
    """
    session = (
        WatchSession.objects.select_related("list__owner")
        .filter(pk=session_id, user=cast(User, request.user))
        .first()
    )
    if session is None:
        raise Http404
    token = request.POST.get("share_token", "").strip()
    if (
        token
        and token != session.via_token
        and access.matches_share_token(session.list, token)
        and access.can_view(request.user, session.list, token)
    ):
        session.via_token = token
        session.save(update_fields=["via_token"])
    if not access.can_view(request.user, session.list, session.via_token or token):
        raise Http404
    return session


def _back_url(request: HttpRequest, lst: MovieList, session_id: int | None = None) -> str:
    base = lst.canonical_url()
    params: dict[str, str] = {}
    sort = access.clean_sort(request.POST.get("sort"))
    if sort != "custom":
        params["sort"] = sort
    raw_view = request.POST.get("view")
    if raw_view in access.VALID_VIEWS and raw_view != "standard":
        params["view"] = raw_view
    if session_id is not None:
        params["watch"] = str(session_id)
    return f"{base}?{urlencode(params)}" if params else base


def _default_name(existing_names: set[str]) -> str:
    year = str(timezone.localdate().year)
    if year not in existing_names:
        return year
    n = 2
    while f"{year} (#{n})" in existing_names:
        n += 1
    return f"{year} (#{n})"


def build_watch_context(
    request: HttpRequest, lst: MovieList, items: list[ListItem]
) -> dict[str, Any]:
    """Build per-user watch checklist state and attach ``item.watch_entry`` without N+1 queries."""
    if not request.user.is_authenticated:
        return {
            "watch_sessions": [],
            "active_session": None,
            "watch_watched_count": 0,
            "watch_total_count": len(items),
            "watch_pct": 0,
            "watch_default_name": str(timezone.localdate().year),
        }
    sessions = list(WatchSession.objects.filter(user=request.user, list=lst))
    selected_raw = request.GET.get("watch", "").strip()
    active: WatchSession | None = None
    if selected_raw == "none":
        active = None
    elif (wanted := parse_id(selected_raw)) is not None:
        active = next((s for s in sessions if s.pk == wanted), sessions[0] if sessions else None)
    elif sessions:
        active = sessions[0]

    entries: dict[int, WatchedItem] = {}
    if active is not None:
        entries = {e.movie_id: e for e in active.entries.all()}
    watched_count = 0
    for item in items:
        entry = entries.get(item.movie_id)
        item.watch_entry = entry  # type: ignore[attr-defined]
        if entry is not None:
            watched_count += 1
    total = len(items)
    pct = round(100 * watched_count / total) if total else 0
    return {
        "watch_sessions": sessions,
        "active_session": active,
        "watch_watched_count": watched_count,
        "watch_total_count": total,
        "watch_pct": pct,
        "watch_default_name": _default_name({s.name for s in sessions}),
    }


def _progress_counts(session: WatchSession) -> tuple[int, int, int]:
    visible_movie_ids = set(access.visible_items(session.list).values_list("movie_id", flat=True))
    watched = session.entries.filter(movie_id__in=visible_movie_ids).count()
    total = len(visible_movie_ids)
    pct = round(100 * watched / total) if total else 0
    return watched, total, pct


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def create_session(request: HttpRequest, short_id: str) -> HttpResponse:
    lst = _list_for_viewer(request, short_id)
    user = cast(User, request.user)
    raw_name = request.POST.get("name", "").strip()[:80]
    track_dates = request.POST.get("track_dates") in ("on", "1", "true", "yes")
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        existing = list(
            WatchSession.objects.filter(user=user, list=lst).values_list("name", flat=True)
        )
        if len(existing) >= MAX_SESSIONS_PER_LIST:
            return HttpResponseBadRequest(
                _("You can have at most %(n)d watch checklists per list.")
                % {"n": MAX_SESSIONS_PER_LIST}
            )
        name = raw_name or _default_name(set(existing))
        session = WatchSession.objects.create(
            user=user,
            list=lst,
            name=name,
            track_dates=track_dates,
            via_token=request.POST.get("share_token", "").strip(),
        )
    return HttpResponseRedirect(_back_url(request, lst, session.pk))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def delete_session(request: HttpRequest, session_id: int) -> HttpResponse:
    session = (
        WatchSession.objects.select_related("list__owner")
        .filter(pk=session_id, user=cast(User, request.user))
        .first()
    )
    if session is None:
        raise Http404
    lst = session.list
    # Back to the list only if this user may still see it: its canonical URL carries the
    # current share token (unlisted) or the title's slug (private), which a revoked
    # viewer must not get.
    visible = access.can_view(request.user, lst, session.via_token)
    session.delete()
    return HttpResponseRedirect(_back_url(request, lst) if visible else reverse("lists:diary"))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def rename_session(request: HttpRequest, session_id: int) -> HttpResponse:
    session = _own_session(request, session_id)
    new_name = request.POST.get("name", "").strip()[:80]
    if not new_name:
        return HttpResponseBadRequest(_("Enter a name for the checklist."))
    session.name = new_name
    session.save(update_fields=["name", "updated_at"])
    return HttpResponseRedirect(_back_url(request, session.list, session.pk))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def toggle_track_dates(request: HttpRequest, session_id: int) -> HttpResponse:
    session = _own_session(request, session_id)
    session.track_dates = not session.track_dates
    session.save(update_fields=["track_dates", "updated_at"])
    return HttpResponseRedirect(_back_url(request, session.list, session.pk))


def _session_and_item(request: HttpRequest, session_id: int) -> tuple[WatchSession, ListItem]:
    session = _own_session(request, session_id)
    movie_id = parse_id(request.POST.get("movie_id", "").strip())
    if movie_id is None:
        raise Http404
    item = (
        access.visible_items(session.list).filter(movie_id=movie_id).select_related("movie").first()
    )
    if item is None:
        raise Http404
    return session, item


def _watch_response(
    request: HttpRequest, session: WatchSession, item: ListItem, entry: WatchedItem | None
) -> HttpResponse:
    if not request.headers.get("HX-Request"):
        return HttpResponseRedirect(_back_url(request, session.list, session.pk))
    watched, total, pct = _progress_counts(session)
    item.watch_entry = entry  # type: ignore[attr-defined]
    raw_layout = request.POST.get("layout", "default")
    watch_layout = raw_layout if raw_layout in VALID_WATCH_LAYOUTS else "default"
    raw_token = request.POST.get("share_token", "").strip()
    verified_token = (
        session.list.share_token if access.matches_share_token(session.list, raw_token) else ""
    )
    context = {
        "list": session.list,
        "item": item,
        "active_session": session,
        "watch_watched_count": watched,
        "watch_total_count": total,
        "watch_pct": pct,
        "oob_progress": True,
        "share_token": verified_token,
        "watch_layout": watch_layout,
    }
    return render(request, "lists/_watch_control.html", context)


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def toggle_item(request: HttpRequest, session_id: int) -> HttpResponse:
    session, item = _session_and_item(request, session_id)
    entry: WatchedItem | None = None
    deleted, _counts = WatchedItem.objects.filter(session=session, movie=item.movie).delete()
    if not deleted:
        watched_on = timezone.localdate() if session.track_dates else None
        # ON CONFLICT DO NOTHING: a double click's second request finds the row made.
        WatchedItem.objects.bulk_create(
            [WatchedItem(session=session, movie=item.movie, watched_on=watched_on)],
            ignore_conflicts=True,
        )
        # A concurrent un-tick may already have removed it: show it unticked then.
        entry = WatchedItem.objects.filter(session=session, movie=item.movie).first()
    WatchSession.objects.filter(pk=session.pk).update(updated_at=timezone.now())
    return _watch_response(request, session, item, entry)


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def set_date(request: HttpRequest, session_id: int) -> HttpResponse:
    session, item = _session_and_item(request, session_id)
    raw_date = request.POST.get("watched_on", "").strip()
    if raw_date == "":
        watched_on: date | None = None
    else:
        try:
            watched_on = date.fromisoformat(raw_date)
        except ValueError:
            return HttpResponseBadRequest(_("Enter a valid date (YYYY-MM-DD)."))
    entry, _created = WatchedItem.objects.update_or_create(
        session=session,
        movie=item.movie,
        defaults={"watched_on": watched_on},
    )
    WatchSession.objects.filter(pk=session.pk).update(updated_at=timezone.now())
    return _watch_response(request, session, item, entry)
