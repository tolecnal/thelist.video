"""Security hardening tests for S1-S8 (MR 1)."""

import time
from datetime import timedelta

import pytest
from allauth.account.internal.flows import login as login_flow
from allauth.mfa.models import Authenticator
from django.core import mail
from django.core.cache import cache
from django.test import Client

from tests.accounts.test_consent import CONSENT
from tests.conftest import PROD_DB, load_settings
from thelist.accounts import tasks as account_tasks
from thelist.accounts.adapters import AccountAdapter
from thelist.lists.transfer import _safe_csv_cell

pytestmark = pytest.mark.django_db

STRONG_PW = "correct-horse-battery-99!"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


# ---- S1: MFA-enabled users must reauthenticate with MFA (never password or email code)


def test_mfa_user_cannot_reauthenticate_with_password_or_email_code(make_user, passkey_for) -> None:
    user = make_user("mfa-user@example.com")
    user.set_password(STRONG_PW)
    user.save()
    passkey_for(user)

    methods = AccountAdapter().get_reauthentication_methods(user)
    ids = [m["id"] for m in methods]
    assert ids and all(i.startswith("mfa_reauthenticate") for i in ids)
    assert "reauthenticate" not in ids
    assert "reauthenticate_by_code" not in ids

    c = Client()
    c.force_login(user)

    # Direct GET/POST to password or email-code reauth redirects to MFA and never reauthenticates.
    r_pw_get = c.get("/accounts/reauthenticate/")
    assert r_pw_get.status_code == 302
    assert "/accounts/2fa/" in r_pw_get["Location"]

    r_pw_post = c.post("/accounts/reauthenticate/", {"password": STRONG_PW})
    assert r_pw_post.status_code == 302
    assert "/accounts/2fa/" in r_pw_post["Location"]

    r_code = c.get("/accounts/reauthenticate/code/")
    assert r_code.status_code == 302
    assert "/accounts/2fa/" in r_code["Location"]

    # A stale/pre-MFA password reauth record in session must NOT satisfy _recent_reauth_required.
    session = c.session
    session[login_flow._AUTHENTICATION_METHODS_USER_SESSION_KEY] = str(user.pk)
    session[login_flow.AUTHENTICATION_METHODS_SESSION_KEY] = [
        {"method": "password", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    r_export = c.post("/accounts/export/")
    assert r_export.status_code == 302
    assert "/accounts/2fa/" in r_export["Location"]


def test_totp_user_also_restricted_to_mfa_reauth_while_non_mfa_users_keep_password_or_code(
    make_user,
) -> None:
    totp_user = make_user("totp@example.com")
    totp_user.set_password(STRONG_PW)
    totp_user.save()
    Authenticator.objects.create(
        user=totp_user, type=Authenticator.Type.TOTP, data={"secret": "JBSWY3DPEHPK3PXP"}
    )
    totp_ids = [m["id"] for m in AccountAdapter().get_reauthentication_methods(totp_user)]
    assert totp_ids == ["mfa_reauthenticate"]

    pw_only = make_user("pw-only@example.com")
    pw_only.set_password(STRONG_PW)
    pw_only.save()
    pw_ids = [m["id"] for m in AccountAdapter().get_reauthentication_methods(pw_only)]
    assert pw_ids[0] == "reauthenticate"

    oauth_only = make_user("oauth-only@example.com")
    oauth_ids = [m["id"] for m in AccountAdapter().get_reauthentication_methods(oauth_only)]
    assert oauth_ids == ["reauthenticate_by_code"]


# ---- S2: Argon2id timing equalization on existing-email signup


def test_existing_email_signup_runs_dummy_password_hash(client, make_user, monkeypatch) -> None:
    make_user("taken@example.com")
    calls: list[str] = []
    real_make_password = __import__(
        "django.contrib.auth.hashers", fromlist=["make_password"]
    ).make_password

    def spy_make_password(password: str | None, *args: object, **kwargs: object) -> str:
        calls.append(password or "")
        return str(real_make_password(password, *args, **kwargs))

    monkeypatch.setattr("thelist.accounts.adapters.make_password", spy_make_password)
    r = client.post(
        "/accounts/signup/",
        {"email": "taken@example.com", "password1": STRONG_PW, "password2": STRONG_PW, **CONSENT},
    )
    assert r.status_code == 302
    assert len(calls) == 1


# ---- S3: Shorter abandoned-signup window & verified-only password reset


def test_abandoned_window_is_short_and_password_reset_skips_unverified(client, make_user) -> None:
    assert timedelta(minutes=30) >= account_tasks.ABANDONED_AFTER

    unverified = make_user("squat@example.com", verified=False)
    unverified.set_password(STRONG_PW)
    unverified.save()
    mail.outbox.clear()
    r = client.post("/accounts/password/reset/", {"email": "squat@example.com"})
    assert r.status_code == 302
    assert mail.outbox == []


# ---- S4: Bounded URL converters & item_views.restore


def test_oversized_int_urls_and_restore_never_500(client, make_user, make_list) -> None:
    for path in (
        "/movies/9999999999-a/",
        "/movies/thumbs/9999999999/",
        "/movies/posters/99999999999999999999/",
        "/p/99999999999999999999/",
    ):
        assert client.get(path).status_code == 404, path

    owner = make_user("owner@example.com")
    lst = make_list(owner)
    client.force_login(owner)
    assert client.get("/movies/9999999999/my-lists/").status_code == 404
    r = client.post(f"/lists/{lst.short_id}/items/restore/", {"tmdb_id": "9999999999"})
    assert r.status_code == 400


# ---- S5: account_already_exists email renders real domain (current_site.domain)


def test_account_already_exists_email_renders_domain_via_allauth(client, make_user) -> None:
    make_user("dup@example.com")
    mail.outbox.clear()
    r = client.post(
        "/accounts/signup/",
        {"email": "dup@example.com", "password1": STRONG_PW, "password2": STRONG_PW, **CONSENT},
    )
    assert r.status_code == 302
    assert len(mail.outbox) == 1
    body = mail.outbox[0].body
    assert "https://testserver/accounts/login/" in body
    assert "https:///accounts/login/" not in body
    assert "for testserver with" in body


# ---- S6: Authenticated homepage sets Cache-Control: private, no-store


def test_authenticated_homepage_sets_no_store(client, user) -> None:
    anon = client.get("/")
    assert "no-store" not in anon.get("Cache-Control", "")

    client.force_login(user)
    authed = client.get("/")
    cc = authed.get("Cache-Control", "")
    assert "private" in cc and "no-store" in cc


# ---- S7: 1-hour PASSWORD_RESET_TIMEOUT & explicit ACCOUNT_DEFAULT_HTTP_PROTOCOL


def test_password_reset_timeout_and_default_http_protocol(settings) -> None:
    assert settings.PASSWORD_RESET_TIMEOUT == 3600
    r = load_settings(
        {"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "thelist.video"},
        code=(
            "import django; django.setup(); from django.conf import settings as s; "
            "print(s.PASSWORD_RESET_TIMEOUT, s.ACCOUNT_DEFAULT_HTTP_PROTOCOL)"
        ),
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "3600 https"


# ---- S8: CSV formula neutralization edge cases


def test_csv_formula_neutralization_edge_cases() -> None:
    assert _safe_csv_cell("\n=1+1").startswith("'")
    assert _safe_csv_cell("  =CMD()").startswith("'")
    assert _safe_csv_cell(" +1+1").startswith("'")
    assert _safe_csv_cell(" -1").startswith("'")
    assert _safe_csv_cell("The Matrix") == "The Matrix"
