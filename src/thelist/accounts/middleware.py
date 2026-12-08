import time
from collections.abc import Callable
from datetime import date
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import logout
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.cache import add_never_cache_headers

from thelist.accounts.consent import has_current_acceptance

EXEMPT_PREFIXES = (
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


class PolicyGateMiddleware:
    """Signed-in users must accept the current policy version before using the site.

    GDPR export and account deletion stay accessible so a user who declines an updated
    policy can still retrieve their data or leave the service.
    """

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
            if request.headers.get("HX-Request"):
                response = HttpResponse()
                response["HX-Redirect"] = target
            else:
                response = HttpResponseRedirect(target)
            add_never_cache_headers(response)
            return response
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
            else:
                response = HttpResponseRedirect(target)
            add_never_cache_headers(response)
            return response
        return self.get_response(request)


class SessionRenewalMiddleware:
    """Keep a signed-in user's session alive for SESSION_COOKIE_AGE after their last visit,
    capped by SESSION_ABSOLUTE_MAX_AGE so sliding sessions cannot live indefinitely.

    Saving the session renews its expiry; marking it once a day avoids a write per request.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            now = int(time.time())
            started = request.session.get("session_started_at")
            if started is None:
                request.session["session_started_at"] = now
            elif now - int(started) > settings.SESSION_ABSOLUTE_MAX_AGE:
                logout(request)
                return self.get_response(request)
            today = date.today().isoformat()
            if request.session.get("renewed_on") != today:
                request.session["renewed_on"] = today
        return self.get_response(request)


GOOGLE_HINT_COOKIE = "google_hint"
GOOGLE_HINT_MAX_AGE = 365 * 24 * 3600
_UNSAFE_HINT_CHARS = frozenset("&=?#\r\n\t %")


def _valid_email(value: str) -> str:
    if not value or any(ch in _UNSAFE_HINT_CHARS for ch in value):
        return ""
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
        hint = _valid_email(request.COOKIES.get(GOOGLE_HINT_COOKIE, ""))
        request.google_hint = hint  # type: ignore[attr-defined]
        request.google_auth_params = (  # type: ignore[attr-defined]
            urlencode({"login_hint": hint}, safe="@") if hint else ""
        )
        response = self.get_response(request)
        if getattr(request, "google_hint_clear", False):  # the account was deleted
            response.delete_cookie(GOOGLE_HINT_COOKIE, samesite="Lax")
            return response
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


class PersonalPagesMiddleware:
    """Account pages show addresses, sign-in methods, auth challenges and personal data:
    never let a browser, proxy or search engine keep or index them.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if request.path.startswith("/accounts/"):
            add_never_cache_headers(response)
            response.setdefault("X-Robots-Tag", "noindex, nofollow")
        return response
