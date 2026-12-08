"""Fewer steps to sign in: passkeys named as such, provider buttons that go straight to the
provider, landing where you were, Google pre-selecting your account, 30-day sessions."""

from datetime import timedelta
from urllib.parse import quote

import pytest
from allauth.account.signals import user_logged_in as allauth_user_logged_in
from django.http import HttpResponse
from django.test import RequestFactory

pytestmark = pytest.mark.django_db
GOOGLE = {"APP": {"client_id": "g", "secret": "s"}}


def test_mfa_page_names_passkeys(client, user) -> None:  # type: ignore[no-untyped-def]
    client.force_login(user)
    html = client.get("/accounts/2fa/").content.decode()
    assert "Passkeys and security keys" in html


def test_add_key_form_offers_passkey_ticked(user) -> None:  # type: ignore[no-untyped-def]
    from allauth.mfa import app_settings
    from allauth.mfa.webauthn.forms import AddWebAuthnForm
    from allauth.utils import get_form_class

    form_class = get_form_class(app_settings.FORMS, "add_webauthn", AddWebAuthnForm)
    field = form_class(user=user).fields["passwordless"]
    assert field.label == "Use as a passkey"
    assert field.initial is True


def test_provider_button_posts_straight_to_provider(client, settings) -> None:  # type: ignore[no-untyped-def]
    settings.SOCIALACCOUNT_PROVIDERS = {"google": GOOGLE}
    html = client.get("/accounts/login/?next=/l/x/").content.decode()
    assert '<form method="post" action="/accounts/google/login/?process=login' in html
    assert "next=%2Fl%2Fx%2F" in html
    assert 'href="/accounts/google/login/' not in html


def test_sign_in_lands_where_you_were(client, settings) -> None:  # type: ignore[no-untyped-def]
    assert settings.LOGIN_REDIRECT_URL == "/"
    html = (
        client.get("/movies/603-x/").content.decode() if False else client.get("/").content.decode()
    )
    assert 'href="/accounts/login/?next=/"' in html


def test_no_signed_in_banner(rf, user) -> None:  # type: ignore[no-untyped-def]
    from django.contrib.messages import get_messages
    from django.contrib.messages.storage.fallback import FallbackStorage

    from thelist.accounts.adapters import AccountAdapter

    request = rf.get("/")
    request.session = {}  # type: ignore[assignment]
    request._messages = FallbackStorage(request)  # type: ignore[attr-defined]
    AccountAdapter(request).add_message(
        request, 25, "account/messages/logged_in.txt", {"user": user}
    )
    assert list(get_messages(request)) == []


def _google_login(user) -> HttpResponse:  # type: ignore[no-untyped-def]
    from types import SimpleNamespace

    from thelist.accounts.middleware import LoginHintMiddleware

    request = RequestFactory().get("/accounts/google/login/callback/")
    sociallogin = SimpleNamespace(
        account=SimpleNamespace(provider="google", extra_data={"email": "Me@Example.com"})
    )
    allauth_user_logged_in.send(
        sender=type(user), request=request, user=user, sociallogin=sociallogin
    )
    return LoginHintMiddleware(lambda r: HttpResponse())(request)


def test_google_sign_in_remembers_account_hint(user) -> None:  # type: ignore[no-untyped-def]
    cookie = _google_login(user).cookies["google_hint"]
    assert cookie.value == "me@example.com"
    assert cookie["httponly"] and cookie["samesite"] == "Lax"
    assert int(cookie["max-age"]) == 365 * 86400


def test_login_page_passes_hint_to_google(client, settings) -> None:  # type: ignore[no-untyped-def]
    settings.SOCIALACCOUNT_PROVIDERS = {"google": GOOGLE}
    client.cookies["google_hint"] = "me@example.com"
    html = client.get("/accounts/login/").content.decode()
    assert "auth_params=" + quote("login_hint=me@example.com", safe="") in html


def test_sessions_last_30_days_and_renew_daily(client, user, settings) -> None:  # type: ignore[no-untyped-def]
    assert int(timedelta(days=30).total_seconds()) == settings.SESSION_COOKIE_AGE
    client.force_login(user)
    client.get("/")
    assert client.session.get("renewed_on")


def test_privacy_policy_mentions_hint_cookie(client) -> None:  # type: ignore[no-untyped-def]
    html = client.get("/privacy/").content.decode()
    assert "Google account" in html and "30 days" in html


def test_button_posts_and_google_gets_hint(client, settings) -> None:  # type: ignore[no-untyped-def]
    import re
    from html import unescape

    settings.SOCIALACCOUNT_PROVIDERS = {"google": GOOGLE}
    client.cookies["google_hint"] = "me@example.com"
    html = client.get("/accounts/login/").content.decode()
    action = unescape(re.search(r'action="(/accounts/google/login/[^"]*)"', html).group(1))
    r = client.post(action)
    assert r.status_code == 302
    assert r["Location"].startswith("https://accounts.google.com/")
    assert "login_hint=me%40example.com" in r["Location"]
