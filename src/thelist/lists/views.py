"""List pages and the list editor. Access decisions come from thelist.lists.access."""

import contextlib
from typing import Any, cast
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils.cache import patch_cache_control, patch_vary_headers
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from thelist.accounts.models import User
from thelist.core.params import parse_id
from thelist.core.ratelimit import ratelimit
from thelist.core.site_settings import get_setting
from thelist.lists import access, collection_views, og, view_modes, watch_views
from thelist.lists.forms import ListForm
from thelist.lists.models import (
    ListBookmark,
    ListImport,
    MovieList,
    Report,
    WatchSession,
    new_share_token,
)
from thelist.lists.tasks import delete_og, queue_og

V = MovieList.Visibility
DEFAULT_OG_IMAGE = "img/og-default.jpg"


def _edit_url(lst: MovieList) -> str:
    return lst.get_absolute_url() + "edit/"


def _not_public(response: HttpResponse) -> HttpResponse:
    """Pages of unlisted and private lists: no indexing, no shared caches (spec §15)."""
    response["X-Robots-Tag"] = "noindex, nofollow"
    patch_cache_control(response, private=True, no_store=True)
    return response


def _card_path(lst: MovieList) -> str:
    if lst.visibility == V.UNLISTED:
        return reverse("lists:shared_card", kwargs={"token": lst.share_token})
    return reverse("lists:card", kwargs={"slug": lst.slug, "short_id": lst.short_id})


def _og(
    request: HttpRequest,
    lst: MovieList,
    grid: str = "fan",
    custom_items: list[int] | None = None,
    *,
    ratio: str = "landscape",
    show_ranks: bool = False,
    show_title: bool = True,
    all_visible: list[Any] | None = None,
) -> dict[str, str] | None:
    """Open Graph data for public and unlisted lists; private lists get none (spec §15)."""
    if not access.can_have_preview(lst):
        return None
    grid = og.clean_grid(grid)
    ratio = og.clean_ratio(ratio)
    description = lst.description or _("A movie list by %(name)s on thelist.video") % {
        "name": lst.owner.public_name
    }
    has_custom_card = (
        grid != "fan" or bool(custom_items) or ratio != "landscape" or show_ranks or not show_title
    )
    if has_custom_card:
        digest = og.og_hash(
            lst,
            grid=grid,
            custom_tmdb_ids=custom_items,
            ratio=ratio,
            show_ranks=show_ranks,
            show_title=show_title,
            all_visible=all_visible,
        )[:12]
        page_params: dict[str, str] = {}
        card_params: dict[str, str] = {"grid": grid}
        if grid != "fan":
            page_params["grid"] = grid
        if ratio != "landscape":
            page_params["ratio"] = ratio
            card_params["ratio"] = ratio
        if show_ranks:
            page_params["ranks"] = "1"
            card_params["ranks"] = "1"
        if not show_title:
            page_params["title"] = "0"
            card_params["title"] = "0"
        if custom_items:
            encoded_items = og.format_item_ids(custom_items)
            page_params["items"] = encoded_items
            card_params["items"] = encoded_items
        card_params["v"] = digest
        url = request.build_absolute_uri(f"{lst.canonical_url()}?{urlencode(page_params)}")
        image = request.build_absolute_uri(f"{_card_path(lst)}?{urlencode(card_params)}")
        width, height = og.STORY_SIZE if ratio == "story" else og.SIZE
        return {
            "url": url,
            "image": image,
            "description": description,
            "width": str(width),
            "height": str(height),
        }
    image = settings.MEDIA_URL + lst.og_image if lst.og_image else static(DEFAULT_OG_IMAGE)
    return {
        "url": request.build_absolute_uri(lst.canonical_url()),
        "image": request.build_absolute_uri(image),
        "description": description,
        "width": "1200",
        "height": "630",
    }


def _cover_backdrop_url(lst: MovieList) -> str:
    poster = lst.cover_poster
    if poster is None or poster.status != "ready":
        return ""
    jpg = poster.files.get("jpg") or {}
    name = jpg.get("342") or jpg.get("185") or next(iter(jpg.values()), "")
    return default_storage.url(name) if name else ""


def _page_url(
    path: str,
    page: int,
    *,
    sort: str,
    view_mode: str,
    grid: str,
    active_session: WatchSession | None,
    filter_q: str,
    filter_genre: str,
    filter_unwatched: bool,
) -> str:
    """The list's URL for another page, keeping its sort, view and filters."""
    base = _clear_filters_url(
        path, sort=sort, view_mode=view_mode, grid=grid, active_session=active_session
    )
    params: dict[str, str] = {}
    if filter_q:
        params["q"] = filter_q
    if filter_genre:
        params["genre"] = filter_genre
    if filter_unwatched:
        params["unwatched"] = "1"
    params["page"] = str(page)
    return f"{base}{'&' if '?' in base else '?'}{urlencode(params)}"


def _clear_filters_url(
    path: str, *, sort: str, view_mode: str, grid: str, active_session: WatchSession | None
) -> str:
    params: dict[str, str] = {}
    if sort != "custom":
        params["sort"] = sort
    if view_mode != "standard":
        params["view"] = view_mode
    if grid and grid != "fan":
        params["grid"] = grid
    if active_session is not None:
        params["watch"] = str(active_session.pk)
    return f"{path}?{urlencode(params)}" if params else path


def _render_list(request: HttpRequest, lst: MovieList) -> HttpResponse:
    not_public = lst.visibility != V.PUBLIC or not access.can_have_preview(lst)
    sort = access.clean_sort(request.GET.get("sort"))
    view_mode, view_from_query, view_from_cookie = view_modes.resolve_view(request)
    grid, dims = og.parse_grid(request.GET.get("grid"))
    ratio = og.clean_ratio(request.GET.get("ratio"))
    show_ranks = og.clean_bool_flag(request.GET.get("ranks"), default=False)
    show_title = og.clean_bool_flag(request.GET.get("title"), default=True)
    is_owner = request.user.is_authenticated and lst.owner_id == request.user.pk
    can_share = access.can_have_preview(lst)

    all_items = list(access.visible_items(lst, sort=sort))
    watch_ctx = watch_views.build_watch_context(request, lst, all_items)
    view_modes.attach_display_meta(all_items)
    active_session = watch_ctx["active_session"]
    list_genres = view_modes.available_genres(all_items)

    filter_q = request.GET.get("q", "").strip()[:100]
    filter_genre = request.GET.get("genre", "").strip()[:40]
    if filter_genre and filter_genre not in list_genres:
        filter_genre = ""
    filter_unwatched = request.GET.get("unwatched") == "1" and active_session is not None
    is_filtered = bool(filter_q or filter_genre or filter_unwatched)
    items = (
        view_modes.filter_items(
            all_items,
            query=filter_q,
            genre=filter_genre,
            unwatched_only=filter_unwatched,
            has_session=active_session is not None,
        )
        if is_filtered
        else all_items
    )

    list_summary = view_modes.build_list_summary(items, active_session)
    item_groups = (
        view_modes.build_item_groups(items, active_session, sort=sort)
        if view_mode == "grouped"
        else []
    )
    filtered_count = len(items)
    # Visitors page through the list; the owner sees it whole (reordering needs every item,
    # and their edit page shows them all anyway).
    page, start, stop = (
        (1, 0, filtered_count)
        if is_owner
        else view_modes.page_window(filtered_count, request.GET.get("page"))
    )
    if view_mode == "grouped":
        item_groups = view_modes.page_groups(item_groups, start, stop)
        items = [item for group in item_groups for item in group["items"]]
    else:
        items = items[start:stop]
    collection_views.attach_owned_copies(items, viewer=request.user, lst=lst)
    more_url = (
        _page_url(
            request.path,
            page + 1,
            sort=sort,
            view_mode=view_mode,
            grid=grid,
            active_session=active_session,
            filter_q=filter_q,
            filter_genre=filter_genre,
            filter_unwatched=filter_unwatched,
        )
        if stop < filtered_count
        else ""
    )
    view_links = view_modes.build_view_links(
        request.path,
        current_view=view_mode,
        sort=sort,
        grid=grid,
        active_session=active_session,
        filter_q=filter_q,
        filter_genre=filter_genre,
        filter_unwatched=filter_unwatched,
    )
    is_htmx = bool(request.headers.get("HX-Request"))
    if is_htmx and request.headers.get("HX-Trigger") == "list-more-link":
        template = "lists/_items_more.html"  # "Show more": just the next page's movies
    elif is_htmx and request.headers.get("HX-Target") == "list-view":
        template = "lists/_view.html"
    else:
        template = "lists/detail.html"
    is_full_page = template == "lists/detail.html"

    default_items = (
        (all_items if sort == "custom" else list(access.visible_items(lst)))
        if (is_full_page and can_share)
        else []
    )
    custom_items = (
        og.clean_item_ids_for_list(
            lst, request.GET.get("items"), grid=grid, all_visible=default_items
        )
        if (is_full_page and can_share)
        else []
    )
    share_items = (
        og.resolve_items(
            lst, limit=60, custom_tmdb_ids=custom_items or None, all_visible=default_items
        )
        if (is_full_page and can_share)
        else []
    )
    is_bookmarked = (
        is_full_page
        and request.user.is_authenticated
        and not is_owner
        and ListBookmark.objects.filter(user_id=request.user.pk, list=lst).exists()
    )
    context = {
        "og": _og(
            request,
            lst,
            grid=grid,
            custom_items=custom_items or None,
            ratio=ratio,
            show_ranks=show_ranks,
            show_title=show_title,
            all_visible=default_items,
        )
        if is_full_page
        else None,
        "list": lst,
        "cover_backdrop_url": _cover_backdrop_url(lst) if is_full_page else "",
        "items": items,
        "filtered_count": filtered_count,
        "more_url": more_url,
        "more_remaining": filtered_count - stop,
        "more_target": "#list-items tbody" if view_mode == "table" else "#list-items",
        "total_item_count": len(all_items),
        "list_genres": list_genres,
        "filter_q": filter_q,
        "filter_genre": filter_genre,
        "filter_unwatched": filter_unwatched,
        "is_filtered": is_filtered,
        "clear_filters_url": _clear_filters_url(
            request.path,
            sort=sort,
            view_mode=view_mode,
            grid=grid,
            active_session=active_session,
        ),
        "sort": sort,
        "sort_options": access.sort_options(),
        "view_mode": view_mode,
        "view_links": view_links,
        "list_summary": list_summary,
        "item_groups": item_groups,
        "grouped_by_watch": active_session is not None,
        "is_owner": is_owner,
        "is_bookmarked": is_bookmarked,
        "reorderable": is_owner and sort == "custom" and view_mode != "grouped" and not is_filtered,
        "noindex": not_public,
        "can_share": can_share,
        "share_token": lst.share_token if lst.visibility == V.UNLISTED else "",
        "share_base_url": request.build_absolute_uri(lst.canonical_url()) if can_share else "",
        "card_base_url": _card_path(lst) if can_share else "",
        "card_version": og.list_card_version(lst, all_visible=default_items)
        if (is_full_page and can_share)
        else "",
        "grid": grid,
        "grid_cols": dims[0] if dims else 3,
        "grid_rows": dims[1] if dims else 2,
        "grid_dim_choices": range(og.MIN_GRID_DIM, og.MAX_GRID_DIM + 1),
        "grid_options": og.GRID_OPTIONS,
        "card_ratio": ratio,
        "card_ranks": show_ranks,
        "card_title": show_title,
        "share_items": share_items,
        "custom_items_csv": og.format_item_ids(custom_items),
        "default_items_csv": og.format_item_ids([it.movie.tmdb_id for it in default_items[:60]])
        if (is_full_page and can_share)
        else "",
        **watch_ctx,
    }
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request", "HX-Target", "HX-Trigger"])
    if view_from_query:
        response.set_cookie(
            access.LIST_VIEW_COOKIE,
            view_mode,
            max_age=access.LIST_VIEW_COOKIE_MAX_AGE,
            httponly=True,
            samesite="Lax",
            secure=not settings.DEBUG,
        )
    if not_public:
        _not_public(response)
    elif request.user.is_authenticated or view_from_query or view_from_cookie:
        patch_cache_control(response, private=True)
    return response


def _card_response(request: HttpRequest, lst: MovieList) -> HttpResponse:
    if not access.can_have_preview(lst):
        raise Http404
    grid = og.clean_grid(request.GET.get("grid"))
    ratio = og.clean_ratio(request.GET.get("ratio"))
    show_ranks = og.clean_bool_flag(request.GET.get("ranks"), default=False)
    show_title = og.clean_bool_flag(request.GET.get("title"), default=True)
    custom_items = og.clean_item_ids_for_list(lst, request.GET.get("items"), grid=grid)
    data = og.get_or_render_card(
        lst,
        grid=grid,
        custom_tmdb_ids=custom_items or None,
        ratio=ratio,
        show_ranks=show_ranks,
        show_title=show_title,
    )
    response = HttpResponse(data, content_type="image/jpeg")
    response["X-Content-Type-Options"] = "nosniff"
    if request.GET.get("download") == "1":
        suffix = f"{grid}-{ratio}" if ratio != "landscape" else grid
        response["Content-Disposition"] = f'attachment; filename="{lst.slug}-{suffix}.jpg"'
    if lst.visibility != V.PUBLIC:
        _not_public(response)
    elif request.GET.get("v"):
        patch_cache_control(response, public=True, max_age=86400)
    else:
        patch_cache_control(response, no_cache=True)
    return response


@ratelimit("list_view", "ratelimit.list_view")
def detail(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_list_by_short_id(request.user, short_id)
    if slug != lst.slug:
        # Temporary: a renamed list may get its old name back, and a remembered 301
        # would then loop. The page's canonical link names the real URL for search engines.
        return HttpResponseRedirect(lst.get_absolute_url())
    return _render_list(request, lst)


@require_GET
@ratelimit("card", "ratelimit.card")
def card(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_list_by_short_id(request.user, short_id)
    return _card_response(request, lst)


@ratelimit("list_view", "ratelimit.list_view")
def shared(request: HttpRequest, token: str) -> HttpResponse:
    lst = access.get_list_by_token(request.user, token)
    if lst.visibility == V.PUBLIC:
        # Temporary: the owner may make it unlisted again, and browsers cache 301s forever.
        return HttpResponseRedirect(lst.get_absolute_url())
    return _render_list(request, lst)


@require_GET
@ratelimit("card", "ratelimit.card")
def shared_card(request: HttpRequest, token: str) -> HttpResponse:
    lst = access.get_list_by_token(request.user, token)
    return _card_response(request, lst)


def save_list(
    form: ListForm, *, cover_poster_id: int | None = None, set_cover: bool = False
) -> MovieList:
    """Save only the edited fields: the worker may have changed og_image meanwhile.

    Making a list private revokes its share link: the owner may have gone private to
    stop a leaked link, which must not come back if the list is unlisted again later.
    """
    was_private = form.initial.get("visibility") == V.PRIVATE
    lst: MovieList = form.save(commit=False)
    fields = ["title", "slug", "description", "visibility", "accent", "updated_at"]
    if set_cover:
        lst.cover_poster_id = cover_poster_id
        fields.append("cover_poster")
    if lst.visibility == V.PRIVATE and not was_private:
        lst.share_token = new_share_token()
        fields.append("share_token")
    lst.save(update_fields=fields)
    queue_og(lst)
    return lst


@login_required
@ratelimit("write", "ratelimit.write", methods=("POST",))
def create(request: HttpRequest) -> HttpResponse:
    form = ListForm(request.POST or None, initial={"visibility": V.PRIVATE})
    if request.method == "POST" and form.is_valid():
        limit = int(get_setting("lists.max_per_user"))
        with transaction.atomic():
            # Lock the owner so two requests at once can't both pass the limit.
            owner = User.objects.select_for_update().get(pk=cast(User, request.user).pk)
            full = MovieList.objects.filter(owner=owner).count() >= limit
            if not full:
                form.instance.owner = owner
                lst = form.save()
        if full:
            form.add_error(None, _("You can have at most %(n)d lists.") % {"n": limit})
        else:
            queue_og(lst)
            return HttpResponseRedirect(_edit_url(lst))
    return _not_public(render(request, "lists/form.html", {"form": form}))


@login_required
@ratelimit("write", "ratelimit.write", methods=("POST",))
def edit(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    items = list(access.visible_items(lst))
    collection_views.attach_owned_copies(items, viewer=request.user, lst=lst, editor=True)
    valid_posters: dict[int, str] = {}
    cover_choices: list[dict[str, object]] = []
    for it in items:
        poster = it.display_poster
        if poster is not None and poster.status == "ready" and poster.pk not in valid_posters:
            valid_posters[poster.pk] = it.movie.title
            cover_choices.append({"poster_id": poster.pk, "title": it.movie.title})

    form = ListForm(request.POST or None, instance=lst)
    if request.method == "POST" and form.is_valid():
        cover_id = parse_id(request.POST.get("cover_poster", "").strip())
        if cover_id not in valid_posters:
            cover_id = None
        set_cover = "cover_poster" in request.POST
        lst = save_list(form, cover_poster_id=cover_id, set_cover=set_cover)
        return HttpResponseRedirect(_edit_url(lst))
    latest_import = ListImport.objects.filter(list=lst, user=cast(User, request.user)).first()
    context = {
        "list": lst,
        "form": form,
        "items": items,
        "editing": True,
        "cover_choices": cover_choices,
        "latest_import": latest_import,
    }
    return _not_public(render(request, "lists/edit.html", context))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def delete(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    if request.POST.get("confirm") != "yes":
        return HttpResponseBadRequest(_("Tick the box to confirm deleting this list."))
    lst.delete()
    delete_og(lst)
    return HttpResponseRedirect("/")


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def regenerate_token(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    lst.regenerate_token()
    if lst.visibility == V.UNLISTED:
        queue_og(lst)
    return HttpResponseRedirect(_edit_url(lst))


HOME_LISTS = 24


def _saved_list_ids(user: User) -> set[int]:
    """Other people's lists the user bookmarked or tracks, and may still see.

    Each remembers the share token it was saved with; an unlisted list shows only while
    that is still its token (access.can_view).
    """
    tokens: dict[int, set[str]] = {}
    for model in (ListBookmark, WatchSession):
        for list_id, token in model.objects.filter(user=user).values_list("list_id", "via_token"):
            tokens.setdefault(list_id, set()).add(token)
    if not tokens:
        return set()
    candidates = (
        MovieList.objects.filter(pk__in=tokens)
        .exclude(owner=user)
        .select_related("owner")
        .only("pk", "owner_id", "visibility", "share_token", "hidden_at", "owner__suspended_at")
    )
    return {
        lst.pk for lst in candidates if any(access.can_view(user, lst, t) for t in tokens[lst.pk])
    }


def home(request: HttpRequest) -> HttpResponse:
    context = {"lists": access.with_cards(access.public_lists())[:HOME_LISTS]}
    if request.user.is_authenticated:
        user = request.user
        mine = MovieList.objects.filter(owner=user).order_by("-updated_at")
        context["my_lists"] = access.with_cards(mine)
        saved_ids = _saved_list_ids(user)
        if saved_ids:
            saved_qs = MovieList.objects.filter(pk__in=saved_ids).order_by("-updated_at")
            context["saved_lists"] = access.with_cards(saved_qs)
    response = render(request, "lists/home.html", context)
    if request.user.is_authenticated:  # shows the user's private list titles and unlisted links
        patch_cache_control(response, private=True, no_store=True)
    return response


@ratelimit("browse", "ratelimit.browse")
def profile(request: HttpRequest, user_id: int) -> HttpResponse:
    # Only people with something public (or yourself): the profile shows the display name,
    # which is otherwise shown only on public lists.
    person = get_object_or_404(User, pk=user_id, is_active=True, suspended_at__isnull=True)
    public = access.public_lists().filter(owner=person)
    has_public = public.exists()
    if request.user.pk != person.pk and not has_public:
        raise Http404
    lists = access.with_cards(public)[:100]
    response = render(request, "lists/profile.html", {"person": person, "lists": lists})
    if not has_public:
        _not_public(response)
    elif request.user.is_authenticated:
        patch_cache_control(response, private=True)
    return response


def robots_txt(request: HttpRequest) -> HttpResponse:
    sitemap = request.build_absolute_uri("/sitemap.xml")
    lines = [
        "User-agent: *",
        "Disallow: /accounts/",
        "Disallow: /admin/",
        "Disallow: /movies/search/",
        "Disallow: /lists/",
        f"Sitemap: {sitemap}",
        "",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")


class ReportForm(forms.Form):
    reason = forms.ChoiceField(choices=Report.Reason.choices)
    details = forms.CharField(max_length=500, required=False)


@login_required
@require_POST
@ratelimit("report", "ratelimit.report")
def report(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    """Report a public list to the moderators (spec §11)."""
    lst = access.get_list_by_short_id(None, short_id)  # public and visible, as anyone sees it
    if lst.owner_id == request.user.pk:
        raise Http404
    form = ReportForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest(_("Choose a reason (details up to 500 characters)."))
    already = Report.objects.filter(
        list=lst, reporter_id=request.user.pk, resolved_at__isnull=True
    ).exists()
    if not already:
        with contextlib.suppress(IntegrityError), transaction.atomic():
            Report.objects.create(list=lst, reporter_id=request.user.pk, **form.cleaned_data)
    if not request.headers.get("HX-Request"):
        messages.success(request, _("Thanks, a moderator will look at it."))
        return HttpResponseRedirect(lst.get_absolute_url())
    return render(request, "lists/_report.html", {"list": lst, "thanks": True})
