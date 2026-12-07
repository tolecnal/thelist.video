"""Who may use /admin/ (spec §13): allowlisted, verified email, MFA enabled.

Checked live on every admin request, so removing someone from the allowlist takes effect
immediately. Everyone else gets a 404: the admin's existence is not advertised.
"""

from collections.abc import Callable
from typing import Any

from allauth.account.models import EmailAddress
from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from django.conf import settings
from django.contrib import admin
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse

from thelist.accounts.models import AdminAllowlistEntry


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
    return _verified_admin_email(user) and bool(get_mfa_adapter().is_mfa_enabled(user))


def sync_staff_flags(user: Any) -> None:
    """Keep is_staff/is_superuser equal to admin access (allowlist, verified email, MFA).

    The live gate (is_admin_allowed) decides access; the flags only mirror it for code
    that reads them, and give the admin its model permissions.
    """
    allowed = is_admin_allowed(user)
    if user.is_staff != allowed or user.is_superuser != allowed:
        user.is_staff = user.is_superuser = allowed
        user.save(update_fields=["is_staff", "is_superuser"])


class ThelistAdminSite(admin.AdminSite):
    site_header = "thelist.movie admin"
    site_title = "thelist.movie admin"

    def has_permission(self, request: HttpRequest) -> bool:
        return is_admin_allowed(request.user)

    def admin_view(  # type: ignore[override]
        self, view: Callable[..., HttpResponse], cacheable: bool = False
    ) -> Callable[..., HttpResponse]:
        inner = super().admin_view(view, cacheable)

        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if not self.has_permission(request):
                raise Http404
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

        return [
            path("dashboard/", view(dashboard.index_view), name="dashboard"),
            path(
                "dashboard/requests/",
                view(dashboard.metrics_view, kind="request"),
                name="dashboard_requests",
            ),
            path(
                "dashboard/tmdb/", view(dashboard.metrics_view, kind="tmdb"), name="dashboard_tmdb"
            ),
            *super().get_urls(),
        ]

    def login(self, request: HttpRequest, extra_context: Any = None) -> HttpResponse:
        # No admin login form: people sign in through the site, then come here.
        if not self.has_permission(request):
            raise Http404
        return HttpResponseRedirect(reverse("admin:index", current_app=self.name))
