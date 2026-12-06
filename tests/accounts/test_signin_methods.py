"""Spec §8: sign-in is Google, GitHub or a passkey. Email codes are not a sign-in method."""

import pytest
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount

from thelist.accounts.models import User


@pytest.mark.django_db
def test_login_post_with_email_cannot_start_code_login(client, user, mailoutbox) -> None:
    r = client.post("/accounts/login/", {"login": user.email})
    assert r.status_code == 200
    assert mailoutbox == []
    assert "/login/code/" not in r.headers.get("Location", "")


@pytest.mark.django_db
def test_login_page_has_no_email_field(client) -> None:
    html = client.get("/accounts/login/").content.decode()
    assert 'name="login"' not in html
    assert "passkey" in html.lower()


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/accounts/login/code/", "/accounts/login/code/confirm/"])
def test_login_code_urls_are_gone(client, path) -> None:
    assert client.get(path).status_code == 404


@pytest.mark.django_db
def test_plain_signup_goes_to_passkey_signup(client) -> None:
    r = client.get("/accounts/signup/")
    assert r.status_code == 302
    assert r.url == "/accounts/signup/passkey/"


@pytest.mark.django_db
def test_plain_signup_post_creates_no_user(client) -> None:
    client.post(
        "/accounts/signup/",
        {"email": "new@example.com", "age_confirmed": "on", "accept_policy": "on"},
    )
    assert not User.objects.filter(email="new@example.com").exists()


@pytest.mark.django_db
def test_passkey_signup_page_still_works(client) -> None:
    assert client.get("/accounts/signup/passkey/").status_code == 200


@pytest.mark.django_db
def test_remove_last_passkey_view_is_refused(fresh_login, user, passkey_for) -> None:
    key = passkey_for(user)
    client = fresh_login(user)
    r = client.post(f"/accounts/2fa/webauthn/keys/{key.pk}/remove/", follow=True)
    assert Authenticator.objects.filter(pk=key.pk).exists()
    assert "another sign-in method" in r.content.decode()


@pytest.mark.django_db
def test_remove_passkey_view_allowed_with_provider(fresh_login, user, passkey_for) -> None:
    SocialAccount.objects.create(user=user, provider="github", uid="gh-9")
    key = passkey_for(user)
    client = fresh_login(user)
    client.post(f"/accounts/2fa/webauthn/keys/{key.pk}/remove/")
    assert not Authenticator.objects.filter(pk=key.pk).exists()
