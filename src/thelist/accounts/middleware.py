from collections.abc import Callable
from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse

from thelist.accounts.consent import has_current_acceptance

EXEMPT_PREFIXES = (
    "/accounts/consent/",
    "/accounts/logout/",
    "/privacy/",
    "/terms/",
    "/about/",
    "/static/",
    "/media/",
    "/healthz",
    "/readyz",
)


class PolicyGateMiddleware:
    """Signed-in users must accept the current policy version before using the site."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user = request.user
        if (
            user.is_authenticated
            and not request.path.startswith(EXEMPT_PREFIXES)
            and not has_current_acceptance(user)
        ):
            target = (
                reverse("accounts:consent") + "?" + urlencode({"next": request.get_full_path()})
            )
            return HttpResponseRedirect(target)
        return self.get_response(request)


SUSPENDED_ALLOWED = (
    "/accounts/consent/",
    "/accounts/logout/",
    "/accounts/delete/",
    "/accounts/export/",
    "/accounts/reauthenticate/",
    "/accounts/2fa/reauthenticate/",
    "/accounts/2fa/webauthn/reauthenticate/",
    "/privacy/",
    "/terms/",
    "/about/",
    "/static/",
    "/media/",
    "/healthz",
    "/readyz",
)


class SuspendedUserMiddleware:
    """A suspended user may only reach account settings to export or delete (spec §11)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user = request.user
        if (
            user.is_authenticated
            and getattr(user, "suspended_at", None) is not None
            and not (request.path == reverse("accounts:settings") and request.method == "GET")
            and not request.path.startswith(SUSPENDED_ALLOWED)
        ):
            target = reverse("accounts:settings")
            if request.headers.get("HX-Request"):
                response = HttpResponse(status=403)
                response["HX-Redirect"] = target
                return response
            return HttpResponseRedirect(target)
        return self.get_response(request)
