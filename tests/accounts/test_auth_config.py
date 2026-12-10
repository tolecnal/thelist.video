import re

import pytest

from tests.conftest import PROD_DB, load_settings


@pytest.mark.django_db
def test_login_page_offers_providers_passkey_and_password(client) -> None:
    r = client.get("/accounts/login/")
    assert r.status_code == 200
    html = r.content.decode()
    assert "Google" in html
    assert "GitHub" in html
    assert "passkey" in html.lower()
    assert 'name="login"' in html
    assert 'type="password"' in html
    assert "/accounts/password/reset/" in html


@pytest.mark.django_db
def test_login_page_uses_site_layout(client) -> None:
    html = client.get("/accounts/login/").content.decode()
    assert "not endorsed or certified by TMDB" in html  # site footer from base.html
    assert "Menu:" not in html  # allauth's unstyled default layout is replaced


@pytest.mark.django_db
def test_signup_page_has_no_password_field(client) -> None:
    html = client.get("/accounts/signup/passkey/").content.decode()
    assert 'name="email"' in html
    assert 'type="password"' not in html


def test_tokens_never_stored(settings) -> None:
    assert settings.SOCIALACCOUNT_STORE_TOKENS is False


def test_provider_without_credentials_is_omitted() -> None:
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "print(sorted(s.SOCIALACCOUNT_PROVIDERS))"
    )
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "GOOGLE_CLIENT_ID": "gid",
            "GOOGLE_CLIENT_SECRET": "gsecret",
        },
        code=code,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "['google']"


@pytest.mark.django_db
def test_auth_pages_keep_strict_csp(client) -> None:
    r = client.get("/accounts/login/")
    assert "unsafe-eval" not in r.headers["Content-Security-Policy"]
    assert "unsafe-inline" not in r.headers["Content-Security-Policy"]
    html = r.content.decode()
    for tag in re.findall(r"<script\b[^>]*>", html, re.IGNORECASE):
        executable_inline = "src=" not in tag and 'type="application/json"' not in tag
        if executable_inline:
            assert "nonce=" in tag, tag


@pytest.mark.django_db
def test_header_shows_sign_in_for_anonymous(client) -> None:
    html = client.get("/about/").content.decode()
    assert 'href="/accounts/login/?next=/about/"' in html


def test_form_action_allows_configured_provider_redirects() -> None:
    """Starting a social sign-in is a POST answered by a redirect to the provider, and
    form-action applies to that redirect too (browsers block it otherwise)."""
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "print(' '.join(s.SECURE_CSP['form-action']))"
    )
    base = {"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "x"}
    google = {"GOOGLE_CLIENT_ID": "gid", "GOOGLE_CLIENT_SECRET": "gsecret"}
    r = load_settings({**base, **google}, code=code)
    assert r.returncode == 0, r.stderr
    sources = set(r.stdout.split())
    assert "https://accounts.google.com" in sources
    assert "https://github.com" not in sources
    r = load_settings(base, code=code)
    assert r.stdout.split() == ["'self'"]
