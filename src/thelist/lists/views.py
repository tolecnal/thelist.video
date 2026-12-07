"""List pages and the list editor. Access decisions come from thelist.lists.access."""

import contextlib
from typing import cast

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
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
from django.utils.cache import patch_cache_control
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from thelist.accounts.models import User
from thelist.core.ratelimit import ratelimit
from thelist.core.site_settings import get_setting
from thelist.lists import access
from thelist.lists.forms import ListForm
from thelist.lists.models import MovieList, Report, new_share_token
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


def _og(request: HttpRequest, lst: MovieList) -> dict[str, str] | None:
    """Open Graph data for public and unlisted lists; private lists get none (spec §15)."""
    if not access.can_have_preview(lst):
        return None
    image = settings.MEDIA_URL + lst.og_image if lst.og_image else static(DEFAULT_OG_IMAGE)
    description = lst.description or _("A movie list by %(name)s on thelist.movie") % {
        "name": lst.owner.public_name
    }
    return {
        "url": request.build_absolute_uri(lst.canonical_url()),
        "image": request.build_absolute_uri(image),
        "description": description,
    }


def _render_list(request: HttpRequest, lst: MovieList) -> HttpResponse:
    not_public = lst.visibility != V.PUBLIC or not access.can_have_preview(lst)
    context = {
        "og": _og(request, lst),
        "list": lst,
        "items": access.visible_items(lst),
        "is_owner": request.user.is_authenticated and lst.owner_id == request.user.pk,
        "noindex": not_public,
    }
    response = render(request, "lists/detail.html", context)
    if not_public:
        _not_public(response)
    return response


def detail(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_list_by_short_id(request.user, short_id)
    if slug != lst.slug:
        # Temporary: a renamed list may get its old name back, and a remembered 301
        # would then loop. The page's canonical link names the real URL for search engines.
        return HttpResponseRedirect(lst.get_absolute_url())
    return _render_list(request, lst)


def shared(request: HttpRequest, token: str) -> HttpResponse:
    lst = access.get_list_by_token(request.user, token)
    if lst.visibility == V.PUBLIC:
        # Temporary: the owner may make it unlisted again, and browsers cache 301s forever.
        return HttpResponseRedirect(lst.get_absolute_url())
    return _render_list(request, lst)


def save_list(form: ListForm) -> MovieList:
    """Save only the edited fields: the worker may have changed og_image meanwhile.

    Making a list private revokes its share link: the owner may have gone private to
    stop a leaked link, which must not come back if the list is unlisted again later.
    """
    was_private = form.initial.get("visibility") == V.PRIVATE
    lst: MovieList = form.save(commit=False)
    fields = ["title", "slug", "description", "visibility", "updated_at"]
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
    form = ListForm(request.POST or None, instance=lst)
    if request.method == "POST" and form.is_valid():
        lst = save_list(form)
        return HttpResponseRedirect(_edit_url(lst))
    context = {"list": lst, "form": form, "items": access.visible_items(lst), "editing": True}
    return _not_public(render(request, "lists/edit.html", context))


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def delete(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    if request.POST.get("confirm") != "yes":
        return HttpResponseBadRequest(_("Tick the box to confirm deleting this list."))
    delete_og(lst)
    lst.delete()
    return HttpResponseRedirect("/")


@login_required
@require_POST
@ratelimit("write", "ratelimit.write")
def regenerate_token(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    lst.regenerate_token()
    return HttpResponseRedirect(_edit_url(lst))


HOME_LISTS = 24


def home(request: HttpRequest) -> HttpResponse:
    context = {"lists": access.with_cards(access.public_lists())[:HOME_LISTS]}
    if request.user.is_authenticated:
        mine = MovieList.objects.filter(owner_id=request.user.pk).order_by("-updated_at")
        context["my_lists"] = access.with_cards(mine)
    response = render(request, "lists/home.html", context)
    if request.user.is_authenticated:  # shows the user's private list titles
        patch_cache_control(response, private=True)
    return response


def profile(request: HttpRequest, user_id: int) -> HttpResponse:
    person = get_object_or_404(User, pk=user_id, is_active=True)
    lists = access.with_cards(access.public_lists().filter(owner=person))
    return render(request, "lists/profile.html", {"person": person, "lists": lists})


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
