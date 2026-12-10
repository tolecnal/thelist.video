"""Email + password sign-up, verification, sign-in, password management, and security invariants."""

import re

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.core import mail
from django.core.cache import cache
from django.test import Client

from tests.accounts.test_consent import CONSENT
from thelist.accounts.adapters import MFAAdapter, SocialAccountAdapter
from thelist.accounts.models import PolicyAcceptance, User
from thelist.core import errors

pytestmark = pytest.mark.django_db

STRONG_PW = "Correct-Horse-Battery-99!"
STRONG_PW_2 = "Another-Strong-Passphrase-42!"


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


def _extract_code(body: str) -> str:
    match = re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4}|[A-Z0-9]{6})\b", body)
    assert match, f"no verification code found in:\n{body}"
    return match.group(1)


def _extract_reset_path(body: str) -> str:
    match = re.search(r"(/accounts/password/reset/key/[^\s]+)", body)
    assert match, f"no reset URL found in:\n{body}"
    return match.group(1)


def test_password_hasher_is_argon2() -> None:
    with_pw = User.objects.create_user(email="pw@example.com", password=STRONG_PW)
    assert with_pw.has_usable_password()
    assert with_pw.password.startswith("argon2$")
    assert with_pw.check_password(STRONG_PW)

    without_pw = User.objects.create_user(email="nopw@example.com")
    assert not without_pw.has_usable_password()


def test_signup_enforces_password_strength_and_consent(client) -> None:
    # Weak password (< 12 chars)
    r = client.post(
        "/accounts/signup/",
        {"email": "weak@example.com", "password1": "Short1!", "password2": "Short1!", **CONSENT},
    )
    assert r.status_code == 200
    assert "password1" in r.context["form"].errors
    assert not User.objects.filter(email="weak@example.com").exists()

    # Missing consent
    r = client.post(
        "/accounts/signup/",
        {"email": "noconsent@example.com", "password1": STRONG_PW, "password2": STRONG_PW},
    )
    assert r.status_code == 200
    assert "accept_policy" in r.context["form"].errors
    assert not User.objects.filter(email="noconsent@example.com").exists()


def test_full_email_password_signup_verification_and_login_flow(client, settings) -> None:
    # 1. Signup page renders email + password + consent with strict CSP.
    get_resp = client.get("/accounts/signup/")
    assert get_resp.status_code == 200
    html = get_resp.content.decode()
    assert 'name="email"' in html and 'name="password1"' in html and 'name="password2"' in html
    assert "unsafe-inline" not in get_resp.headers["Content-Security-Policy"]

    # 2. Submit valid signup -> creates unverified account, sends verification code email.
    mail.outbox.clear()
    post_resp = client.post(
        "/accounts/signup/",
        {
            "email": "alice@example.com",
            "password1": STRONG_PW,
            "password2": STRONG_PW,
            **CONSENT,
        },
    )
    assert post_resp.status_code == 302
    assert post_resp["Location"] == "/accounts/confirm-email/"
    user = User.objects.get(email="alice@example.com")
    assert user.has_usable_password() and user.password.startswith("argon2$")
    assert PolicyAcceptance.objects.filter(user=user, version=settings.POLICY_VERSION).exists()
    assert not EmailAddress.objects.get(user=user, email="alice@example.com").verified
    assert "_auth_user_id" not in client.session  # not signed in until email is verified
    assert len(mail.outbox) == 1
    assert "Movie fan #" not in mail.outbox[0].body
    assert "create an account" in mail.outbox[0].body

    # 3. Attempting to log in before verifying does not activate the session.
    # Clear the 10s confirm_email resend cooldown so allauth routes to /accounts/confirm-email/.
    cache.clear()
    unverified_client = Client()
    r_before = unverified_client.post(
        "/accounts/login/", {"login": "alice@example.com", "password": STRONG_PW}
    )
    assert r_before.status_code == 302
    assert r_before["Location"] == "/accounts/confirm-email/"
    assert "_auth_user_id" not in unverified_client.session

    # 4. Entering the emailed verification code activates and signs in the account.
    code = _extract_code(mail.outbox[0].body)
    confirm_resp = client.post("/accounts/confirm-email/", {"code": code})
    assert confirm_resp.status_code == 302
    assert EmailAddress.objects.get(user=user, email="alice@example.com").verified
    assert client.session.get("_auth_user_id") == str(user.pk)

    # 5. Log out, reject wrong password, accept right password.
    client.post("/accounts/logout/")
    assert "_auth_user_id" not in client.session
    bad = client.post(
        "/accounts/login/", {"login": "alice@example.com", "password": "Wrong-Password-999!"}
    )
    assert bad.status_code == 200 and "_auth_user_id" not in client.session
    good = client.post("/accounts/login/", {"login": "alice@example.com", "password": STRONG_PW})
    assert good.status_code == 302
    assert client.session.get("_auth_user_id") == str(user.pk)


def test_passkey_signup_still_omits_password_fields(client) -> None:
    html = client.get("/accounts/signup/passkey/").content.decode()
    assert 'name="email"' in html
    assert 'type="password"' not in html


def test_password_reset_flow_and_no_enumeration(client, make_user) -> None:
    user = make_user("reset@example.com")
    user.set_password(STRONG_PW)
    user.save()

    # Unknown address: no email sent, same redirect (prevents enumeration).
    mail.outbox.clear()
    r_unknown = client.post("/accounts/password/reset/", {"email": "nobody@example.com"})
    assert r_unknown.status_code == 302
    assert mail.outbox == []

    # Known address: reset email sent, following link updates password.
    r_known = client.post("/accounts/password/reset/", {"email": "reset@example.com"})
    assert r_known.status_code == 302
    assert len(mail.outbox) == 1
    reset_path = _extract_reset_path(mail.outbox[0].body)

    r_key = client.get(reset_path, follow=True)
    assert r_key.status_code == 200
    r_done = client.post(
        r_key.request["PATH_INFO"], {"password1": STRONG_PW_2, "password2": STRONG_PW_2}
    )
    assert r_done.status_code == 302
    user.refresh_from_db()
    assert user.check_password(STRONG_PW_2)
    assert not user.check_password(STRONG_PW)


def test_settings_shows_password_link_and_reauth_uses_password_for_password_users(
    make_user,
) -> None:
    # Passwordless user sees "Set password" and re-auths via email code.
    nopw = make_user("nopw@example.com")
    c1 = Client()
    c1.force_login(nopw)
    assert "/accounts/password/set/" in c1.get("/accounts/").content.decode()
    r1 = c1.post("/accounts/export/")
    assert r1.status_code == 302 and "/accounts/reauthenticate/code/" in r1["Location"]
    assert c1.get(r1["Location"]).status_code == 200

    # Password user sees "Change password" and re-auths via password.
    pw = make_user("haspw@example.com")
    pw.set_password(STRONG_PW)
    pw.save()
    c2 = Client()
    c2.force_login(pw)
    assert "/accounts/password/change/" in c2.get("/accounts/").content.decode()
    r2 = c2.post("/accounts/export/")
    assert r2.status_code == 302 and r2["Location"].startswith("/accounts/reauthenticate/?next=")
    assert c2.get(r2["Location"]).status_code == 200


def test_usable_password_allows_disconnecting_last_provider_or_passkey(
    make_user, passkey_for
) -> None:
    user = make_user("combo@example.com")
    user.set_password(STRONG_PW)
    user.save()
    provider = SocialAccount.objects.create(user=user, provider="github", uid="gh-pw")
    SocialAccountAdapter().validate_disconnect(provider, [provider])
    provider.delete()
    key = passkey_for(user)
    assert MFAAdapter().can_delete_authenticator(key) is True


def test_email_code_login_and_admin_mfa_restrictions_remain(make_user, settings) -> None:
    assert Client().get("/accounts/login/code/").status_code == 404
    assert Client().get("/accounts/login/code/confirm/").status_code == 404

    # Even with a password and ADMIN_EMAILS membership, admin still requires MFA.
    admin = make_user("admin-pw@example.com")
    admin.set_password(STRONG_PW)
    admin.save()
    settings.ADMIN_EMAILS = [admin.email]
    c = Client()
    c.post("/accounts/login/", {"login": admin.email, "password": STRONG_PW})
    assert c.get("/admin/").status_code == 404


def test_password_reset_key_is_redacted_in_logs_and_sentry() -> None:
    raw = "GET /accounts/password/reset/key/1a-d45-secretresettoken/ failed"
    redacted = errors._redact(raw)
    assert "secretresettoken" not in redacted
    assert "/accounts/password/reset/key/[Filtered]/" in redacted
    # Safe static paths remain readable.
    assert (
        errors._redact("/accounts/password/reset/key/done/") == "/accounts/password/reset/key/done/"
    )
    assert (
        errors._redact("/accounts/password/reset/key/set-password/")
        == "/accounts/password/reset/key/set-password/"
    )


def test_password_set_change_accessible_fields_and_gdpr_safety(
    client, make_user, fresh_login
) -> None:
    import json

    from thelist.accounts.gdpr import build_export

    # Styled accessible fields: labels, aria-describedby, no raw helptext spans or echoed password.
    login_html = client.get("/accounts/login/").content.decode()
    assert '<label for="id_login"' in login_html
    assert '<label for="id_password"' in login_html
    assert 'aria-describedby="id_password-help"' in login_html
    assert 'class="helptext"' not in login_html

    bad = client.post("/accounts/login/", {"login": "nobody@example.com", "password": STRONG_PW})
    assert bad.status_code == 200
    assert STRONG_PW not in bad.content.decode()

    # Passwordless user can set a password, then change it (both hashed with Argon2).
    user = make_user("setchange@example.com")
    assert not user.has_usable_password()
    authed = fresh_login(user)
    r_set = authed.post("/accounts/password/set/", {"password1": STRONG_PW, "password2": STRONG_PW})
    assert r_set.status_code == 302
    user.refresh_from_db()
    assert user.has_usable_password() and user.password.startswith("argon2$")

    r_change = authed.post(
        "/accounts/password/change/",
        {"oldpassword": STRONG_PW, "password1": STRONG_PW_2, "password2": STRONG_PW_2},
    )
    assert r_change.status_code == 302
    user.refresh_from_db()
    assert user.check_password(STRONG_PW_2) and user.password.startswith("argon2$")

    # GDPR export must never expose password hashes or the word "password".
    blob = json.dumps(build_export(user))
    assert "argon2" not in blob
    assert '"password"' not in blob.lower()

    # Non-signup email verification also omits the internal "Movie fan #<id>" placeholder.
    mail.outbox.clear()
    r_add = authed.post("/accounts/email/", {"action_add": "", "email": "second@example.com"})
    assert r_add.status_code == 302
    assert len(mail.outbox) == 1
    assert "Movie fan #" not in mail.outbox[0].body
    assert "verify it on" in mail.outbox[0].body
