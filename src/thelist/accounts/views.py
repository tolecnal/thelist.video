import json
import time
from collections.abc import Callable
from functools import partial, wraps
from typing import Any, cast
from urllib.parse import urlencode

from allauth.account import app_settings as allauth_settings
from allauth.account.adapter import get_adapter
from allauth.account.authentication import get_authentication_records
from allauth.account.decorators import reauthentication_required
from allauth.account.internal.flows.reauthentication import did_recently_reauthenticate
from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from allauth.socialaccount.models import SocialAccount
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from thelist.accounts.admin_access import MFA_ADMIN_TYPES
from thelist.accounts.consent import (
    has_any_acceptance,
    has_current_acceptance,
    record_acceptance,
)
from thelist.accounts.forms import ConsentForm
from thelist.accounts.gdpr import delete_account
from thelist.accounts.models import EXPORT_STALE_AFTER, DataExport, User
from thelist.catalog import regions
from thelist.core.ratelimit import ratelimit

PROVIDER_NAMES = {"google": "Google", "github": "GitHub"}


class ProfileForm(forms.ModelForm):  # type: ignore[type-arg]
    watch_region = forms.ChoiceField(required=False, label=_("Streaming country"))

    class Meta:
        model = User
        fields = ("display_name", "watch_region", "show_owned_badges")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        default = regions.region_name(regions.default_region())
        region_field = cast(forms.ChoiceField, self.fields["watch_region"])
        region_field.choices = [
            ("", _("Use site default (%(country)s)") % {"country": default}),
            *sorted(regions.REGIONS.items(), key=lambda kv: kv[1]),
        ]


@login_required
def account_settings(request: HttpRequest) -> HttpResponse:
    user = request.user
    form = ProfileForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Settings saved."))
        return HttpResponseRedirect(reverse("accounts:settings"))
    linked = set(SocialAccount.objects.filter(user=user).values_list("provider", flat=True))
    providers = [
        {"id": pid, "name": PROVIDER_NAMES.get(pid, pid.title()), "linked": pid in linked}
        for pid in settings.SOCIALACCOUNT_PROVIDERS
    ]
    context = {"form": form, "providers": providers, "export": _latest_export(_me(request))}
    return render(request, "accounts/settings.html", context)


@login_required
def consent(request: HttpRequest) -> HttpResponse:
    next_url = request.GET.get("next") or request.POST.get("next") or ""
    form = ConsentForm(request.POST or None, require_age=not has_any_acceptance(_me(request)))
    if request.method == "POST" and form.is_valid():
        record_acceptance(request.user)  # type: ignore[arg-type]
        if url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
            return HttpResponseRedirect(next_url)
        return HttpResponseRedirect(reverse("accounts:settings"))
    safe_next = (
        next_url
        if url_has_allowed_host_and_scheme(next_url, allowed_hosts=None)
        else reverse("accounts:settings")
    )
    context = {"form": form, "next": safe_next, "export": _latest_export(_me(request))}
    return render(request, "accounts/consent.html", context)


@login_required
@reauthentication_required(allow_get=True)  # type: ignore[untyped-decorator]
def delete_account_view(request: HttpRequest) -> HttpResponse:
    """Delete the signed-in account after a recent sign-in check and a confirmation."""
    error = ""
    if request.method == "POST":
        if request.POST.get("confirm") == "yes":
            delete_account(request.user)  # type: ignore[arg-type]
            logout(request)
            request.google_hint_clear = True  # type: ignore[attr-defined]
            messages.success(request, _("Your account and all your lists have been deleted."))
            return HttpResponseRedirect("/")
        error = _("Tick the box to confirm.")
    return render(request, "accounts/delete.html", {"error": error})


def _me(request: HttpRequest) -> User:
    """The signed-in user (these views are all behind login_required)."""
    return cast(User, request.user)


def _latest_export(user: User) -> DataExport | None:
    return (
        DataExport.objects.filter(user=user, expires_at__gt=timezone.now())
        .defer("payload")  # only the download needs it
        .order_by("-created_at")
        .first()
    )


def _has_valid_reauth(request: HttpRequest) -> bool:
    if not did_recently_reauthenticate(request):
        return False
    user = _me(request)
    if not get_mfa_adapter().is_mfa_enabled(user, types=MFA_ADMIN_TYPES):
        return True
    cutoff = time.time() - allauth_settings.REAUTHENTICATION_TIMEOUT
    records = get_authentication_records(request, user)
    return any(
        r.get("reauthenticated") and r.get("method") == "mfa" and float(r.get("at", 0)) >= cutoff
        for r in records
    )


def _recent_reauth_required(
    view: Callable[..., HttpResponse],
) -> Callable[..., HttpResponse]:
    """Like allauth's reauthentication_required, but htmx-aware: the export button is an
    htmx POST, which must navigate to the re-authentication page instead of swapping it in.
    """

    @wraps(view)
    def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if _has_valid_reauth(request):
            return view(request, *args, **kwargs)
        methods = get_adapter(request).get_reauthentication_methods(request.user)
        if not methods:
            raise PermissionDenied
        htmx = request.headers.get("HX-Request") == "true"
        if htmx:
            back = (
                reverse("accounts:settings")
                if has_current_acceptance(_me(request))
                else reverse("accounts:consent")
            )
        else:
            back = request.get_full_path()
        url = f"{methods[0]['url']}?{urlencode({'next': back})}"
        if htmx:
            response = HttpResponse()
            response["HX-Redirect"] = url
            return response
        return HttpResponseRedirect(url)

    return wrapped


@login_required
@require_POST
@_recent_reauth_required
@ratelimit("export", "ratelimit.export")
def export_start(request: HttpRequest) -> HttpResponse:
    from thelist.accounts.tasks import export_data

    user = _me(request)
    with transaction.atomic():
        User.objects.select_for_update().filter(pk=user.pk).first()
        exports = DataExport.objects.filter(user=user).defer("payload")
        pending = exports.filter(
            status=DataExport.Status.PENDING,
            created_at__gte=timezone.now() - EXPORT_STALE_AFTER,
        ).first()
        if pending is not None:  # already being prepared: one at a time
            return render(request, "accounts/_export.html", {"export": pending})
        exports.delete()  # one export per person: a new one replaces the last
        export = DataExport.objects.create(user=user)
        transaction.on_commit(partial(export_data.defer, export_id=export.pk))
    return render(request, "accounts/_export.html", {"export": export})


@login_required
@require_GET
@ratelimit("poll", "ratelimit.poll", quiet=True)
def export_status(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/_export.html", {"export": _latest_export(_me(request))})


@login_required
@require_GET
@_recent_reauth_required
@ratelimit("export_download", "ratelimit.export_download")
def export_download(request: HttpRequest, pk: int) -> HttpResponse:
    export = DataExport.objects.filter(
        pk=pk,
        user=_me(request),
        status=DataExport.Status.READY,
        expires_at__gt=timezone.now(),
    ).first()
    if export is None:
        raise Http404
    body = json.dumps(export.decrypt_payload(), ensure_ascii=False, indent=2)
    response = HttpResponse(body, content_type="application/json")
    name = f"thelist-export-{export.created_at:%Y-%m-%d}.json"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "private, no-store"
    return response
