"""Who may use /admin/ (spec §13): allowlisted, verified email, MFA enabled & verified in session.

Checked live on every admin request, so removing someone from the allowlist or losing MFA
takes effect immediately. Everyone else gets a 404: the admin's existence is not advertised.
"""

import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from allauth.account.authentication import get_authentication_records
from allauth.account.models import EmailAddress
from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from allauth.mfa.models import Authenticator
from django.conf import settings
from django.contrib import admin
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse

from thelist.accounts.models import AdminAllowlistEntry
from thelist.core.params import parse_id

# Only real second factors count for admin access (never an orphaned recovery_codes row).
MFA_ADMIN_TYPES: list[str] = [Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]


def admin_emails() -> set[str]:
    configured = {e.strip().lower() for e in settings.ADMIN_EMAILS if e.strip()}
    stored = set(AdminAllowlistEntry.objects.values_list("email", flat=True))
    return configured | {e.lower() for e in stored}


def _verified_admin_email(user: Any) -> bool:
    allowed = admin_emails()
    if not allowed:
        return False
    verified = EmailAddress.objects.filter(user=user, verified=True).values_list("email", flat=True)
    return any(e.lower() in allowed for e in verified)


def is_admin_allowed(user: Any) -> bool:
    if not (user and user.is_authenticated and user.is_active):
        return False
    if getattr(user, "is_suspended", False):
        return False
    return _verified_admin_email(user) and bool(
        get_mfa_adapter().is_mfa_enabled(user, types=MFA_ADMIN_TYPES)
    )


def session_has_fresh_mfa(request: HttpRequest) -> bool:
    """Confirm the session authenticated with TOTP/WebAuthn within ADMIN_SESSION_MAX_AGE."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    records = get_authentication_records(request, user=user)
    cutoff = time.time() - settings.ADMIN_SESSION_MAX_AGE
    return any(
        r.get("method") == "mfa"
        and r.get("type") in MFA_ADMIN_TYPES
        and float(r.get("at", 0)) >= cutoff
        for r in records
    )


def _mfa_reauth_url(request: HttpRequest) -> str:
    """Send an allowlisted admin whose session lacks fresh MFA to verify their second factor."""
    user = request.user
    has_webauthn = Authenticator.objects.filter(
        user_id=user.pk, type=Authenticator.Type.WEBAUTHN
    ).exists()
    url_name = "mfa_reauthenticate_webauthn" if has_webauthn else "mfa_reauthenticate"
    return f"{reverse(url_name)}?{urlencode({'next': request.get_full_path()})}"


def sync_staff_flags(user: Any) -> None:
    """Keep is_staff/is_superuser equal to admin access (allowlist, verified email, MFA).

    The live gate (is_admin_allowed + session_has_fresh_mfa) decides access; the flags only
    mirror eligibility for code that reads them, and give the admin its model permissions.
    """
    allowed = is_admin_allowed(user)
    if user.is_staff != allowed or user.is_superuser != allowed:
        user.is_staff = user.is_superuser = allowed
        user.save(update_fields=["is_staff", "is_superuser"])


class ThelistAdminSite(admin.AdminSite):
    site_header = "thelist.video admin"
    site_title = "thelist.video admin"

    def has_permission(self, request: HttpRequest) -> bool:
        return is_admin_allowed(request.user) and session_has_fresh_mfa(request)

    def admin_view(  # type: ignore[override]
        self, view: Callable[..., HttpResponse], cacheable: bool = False
    ) -> Callable[..., HttpResponse]:
        inner = super().admin_view(view, cacheable)

        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if not is_admin_allowed(request.user):
                raise Http404
            if not session_has_fresh_mfa(request):
                return HttpResponseRedirect(_mfa_reauth_url(request))
            user: Any = request.user
            if not (user.is_staff and user.is_superuser):  # allowlisted since last sign-in
                sync_staff_flags(user)
            return inner(request, *args, **kwargs)

        return wrapped

    def get_urls(self) -> list[Any]:
        from django.urls import path

        from thelist.core import dashboard

        def view(fn: Callable[..., HttpResponse], **kw: Any) -> Callable[..., HttpResponse]:
            return self.admin_view(lambda request: fn(self, request, **kw))

        def view_on_site(
            request: HttpRequest, content_type_id: str, object_id: str
        ) -> HttpResponse:
            # Only models whose admin offers "View on site" may use the shortcut: a list's
            # URL holds a slug of its title, which may be private.
            from django.contrib.contenttypes.models import ContentType
            from django.contrib.contenttypes.views import shortcut

            ct_id = parse_id(content_type_id)
            if ct_id is None:
                raise Http404
            ct = ContentType.objects.filter(pk=ct_id).first()
            model = ct.model_class() if ct else None
            model_admin = self._registry.get(model) if model else None
            if model_admin is None or model_admin.view_on_site is False:
                raise Http404
            return shortcut(request, ct_id, object_id)

        parent_urls = [u for u in super().get_urls() if getattr(u, "name", None) != "view_on_site"]
        return [
            path(
                "r/<path:content_type_id>/<path:object_id>/",
                self.admin_view(view_on_site),
                name="view_on_site",
            ),
            path("dashboard/", view(dashboard.index_view), name="dashboard"),
            path(
                "dashboard/requests/",
                view(dashboard.metrics_view, kind="request"),
                name="dashboard_requests",
            ),
            path(
                "dashboard/tmdb/", view(dashboard.metrics_view, kind="tmdb"), name="dashboard_tmdb"
            ),
            *parent_urls,
        ]

    def login(self, request: HttpRequest, extra_context: Any = None) -> HttpResponse:
        # No admin login form: people sign in through the site, then come here.
        if not is_admin_allowed(request.user):
            raise Http404
        if not session_has_fresh_mfa(request):
            return HttpResponseRedirect(_mfa_reauth_url(request))
        return HttpResponseRedirect(reverse("admin:index", current_app=self.name))
