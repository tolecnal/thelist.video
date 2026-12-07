from collections.abc import Callable
from datetime import date
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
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


class SessionRenewalMiddleware:
    """Keep a signed-in user's session alive for SESSION_COOKIE_AGE after their last visit.

    Saving the session renews its expiry; marking it once a day avoids a write per request.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            today = date.today().isoformat()
            if request.session.get("renewed_on") != today:
                request.session["renewed_on"] = today
        return self.get_response(request)


GOOGLE_HINT_COOKIE = "google_hint"
GOOGLE_HINT_MAX_AGE = 365 * 24 * 3600


def _valid_email(value: str) -> str:
    try:
        validate_email(value)
    except ValidationError:
        return ""
    return value


class LoginHintMiddleware:
    """Remember which Google account signed in on this device, so the next Google sign-in
    can ask Google to pre-select it (login_hint) instead of showing the account chooser.

    The address stays on this device and goes only to Google, which already knows it.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.google_hint = _valid_email(  # type: ignore[attr-defined]
            request.COOKIES.get(GOOGLE_HINT_COOKIE, "")
        )
        response = self.get_response(request)
        new = _valid_email(getattr(request, "google_hint_to_set", ""))
        if new:
            response.set_cookie(
                GOOGLE_HINT_COOKIE,
                new,
                max_age=GOOGLE_HINT_MAX_AGE,
                secure=settings.SESSION_COOKIE_SECURE,
                httponly=True,
                samesite="Lax",
            )
        return response
