"""Sign-in uses email+password, passkeys, Google or GitHub; email codes are not a login method."""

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
def test_login_page_offers_email_password_and_passkey(client) -> None:
    html = client.get("/accounts/login/").content.decode()
    assert 'name="login"' in html
    assert 'type="password"' in html
    assert "passkey" in html.lower()
    assert "/accounts/login/code/" not in html


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/accounts/login/code/", "/accounts/login/code/confirm/"])
def test_login_code_urls_are_gone(client, path) -> None:
    assert client.get(path).status_code == 404


@pytest.mark.django_db
def test_signup_page_renders_email_and_password_fields(client) -> None:
    r = client.get("/accounts/signup/")
    assert r.status_code == 200
    html = r.content.decode()
    assert 'name="email"' in html
    assert 'name="password1"' in html
    assert 'name="password2"' in html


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


@pytest.mark.django_db
def test_non_passwordless_security_key_does_not_allow_removing_last_signin_method(
    user, passkey_for
) -> None:
    from django.core.exceptions import ValidationError

    from thelist.accounts.adapters import MFAAdapter, SocialAccountAdapter

    non_rk = Authenticator.objects.create(
        user=user,
        type=Authenticator.Type.WEBAUTHN,
        data={
            "name": "2FA key",
            "credential": {"clientExtensionResults": {"credProps": {"rk": False}}},
        },
    )
    provider = SocialAccount.objects.create(user=user, provider="github", uid="gh-10")
    with pytest.raises(ValidationError):
        SocialAccountAdapter().validate_disconnect(provider, [provider])
    provider.delete()
    passkey = passkey_for(user)
    assert MFAAdapter().can_delete_authenticator(passkey) is False
    assert MFAAdapter().can_delete_authenticator(non_rk) is True
