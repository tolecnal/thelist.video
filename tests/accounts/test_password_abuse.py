"""Abuse of password reset and sign-in: takeover via reset, mail floods, targeted lockout."""

import pytest
from allauth.socialaccount.models import SocialAccount
from django.core import mail
from django.core.cache import cache
from django.test import Client

from thelist.accounts import known_device

pytestmark = pytest.mark.django_db

STRONG_PW = "Correct-Horse-Battery-99!"
WRONG_PW = "Wrong-Horse-Battery-00!"
LOGIN = "/accounts/login/"
RESET = "/accounts/password/reset/"


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


def _password_user(make_user, email: str):  # type: ignore[no-untyped-def]
    user = make_user(email)
    user.set_password(STRONG_PW)
    user.save()
    return user


def _signed_in(response) -> bool:  # type: ignore[no-untyped-def]
    return response.status_code == 302 and "_auth_user_id" in response.wsgi_request.session


# M1: a reset mail must not give inbox access a way in to a passwordless account.


def test_no_reset_mail_for_account_without_password(make_user) -> None:
    user = make_user("oauth-only@example.com")
    SocialAccount.objects.create(user=user, provider="github", uid="gh-oauth-only")
    assert not user.has_usable_password()

    mail.outbox.clear()
    response = Client().post(RESET, {"email": "oauth-only@example.com"})

    assert response.status_code == 302  # same answer as any other address
    assert mail.outbox == []


def test_reset_mail_still_sent_to_password_account(make_user) -> None:
    _password_user(make_user, "has-pw@example.com")
    mail.outbox.clear()
    Client().post(RESET, {"email": "has-pw@example.com"})
    assert len(mail.outbox) == 1


# L1: one address gets at most 3 reset mails an hour, from any number of IPs.


def test_reset_mails_per_address_capped_at_three_per_hour(make_user) -> None:
    _password_user(make_user, "flood@example.com")
    mail.outbox.clear()
    for n in range(6):
        Client(REMOTE_ADDR=f"203.0.113.{n + 1}").post(RESET, {"email": "flood@example.com"})
    assert len(mail.outbox) == 3


# L2: failed guesses from elsewhere must not lock the owner's own browser out.


def test_known_device_signs_in_despite_lockout_from_elsewhere(make_user) -> None:
    _password_user(make_user, "victim@example.com")
    owner = Client(REMOTE_ADDR="198.51.100.7")
    first = owner.post(LOGIN, {"login": "victim@example.com", "password": STRONG_PW})
    assert _signed_in(first)
    assert known_device.COOKIE in first.cookies
    owner.post("/accounts/logout/")

    attacker = Client(REMOTE_ADDR="203.0.113.9")
    for _ in range(6):
        attacker.post(LOGIN, {"login": "victim@example.com", "password": WRONG_PW})
    locked = attacker.post(LOGIN, {"login": "victim@example.com", "password": STRONG_PW})
    assert not _signed_in(locked)  # the account-wide limit still stops guessing

    again = owner.post(LOGIN, {"login": "victim@example.com", "password": STRONG_PW})
    assert _signed_in(again)


def test_known_device_has_its_own_failure_limit(make_user) -> None:
    _password_user(make_user, "own-limit@example.com")
    owner = Client(REMOTE_ADDR="198.51.100.8")
    assert _signed_in(owner.post(LOGIN, {"login": "own-limit@example.com", "password": STRONG_PW}))
    owner.post("/accounts/logout/")
    for _ in range(5):
        owner.post(LOGIN, {"login": "own-limit@example.com", "password": WRONG_PW})
    blocked = owner.post(LOGIN, {"login": "own-limit@example.com", "password": STRONG_PW})
    assert not _signed_in(blocked)


def test_device_cookie_of_another_account_does_not_bypass_lockout(make_user) -> None:
    _password_user(make_user, "mine@example.com")
    _password_user(make_user, "target@example.com")
    attacker = Client(REMOTE_ADDR="203.0.113.10")
    assert _signed_in(attacker.post(LOGIN, {"login": "mine@example.com", "password": STRONG_PW}))
    attacker.post("/accounts/logout/")

    for _ in range(5):
        Client(REMOTE_ADDR="203.0.113.11").post(
            LOGIN, {"login": "target@example.com", "password": WRONG_PW}
        )
    # Own device cookie, someone else's address: the shared (locked) limit applies.
    blocked = attacker.post(LOGIN, {"login": "target@example.com", "password": STRONG_PW})
    assert not _signed_in(blocked)


def test_forged_device_cookie_is_ignored(make_user) -> None:
    _password_user(make_user, "forged@example.com")
    for _ in range(5):
        Client(REMOTE_ADDR="203.0.113.12").post(
            LOGIN, {"login": "forged@example.com", "password": WRONG_PW}
        )
    forger = Client(REMOTE_ADDR="203.0.113.13")
    forger.cookies[known_device.COOKIE] = "not-a-signed-value"
    blocked = forger.post(LOGIN, {"login": "forged@example.com", "password": STRONG_PW})
    assert not _signed_in(blocked)


def test_device_cookie_is_httponly_lax_and_scoped_to_accounts(make_user, settings) -> None:
    settings.SESSION_COOKIE_SECURE = True
    _password_user(make_user, "cookie@example.com")
    response = Client().post(LOGIN, {"login": "cookie@example.com", "password": STRONG_PW})
    morsel = response.cookies[known_device.COOKIE]
    assert morsel["httponly"] is True
    assert morsel["secure"] is True
    assert morsel["samesite"] == "Lax"
    assert morsel["path"] == "/accounts/"
    assert int(morsel["max-age"]) == known_device.MAX_AGE
    assert "cookie@example.com" not in morsel.value


def test_privacy_policy_discloses_device_cookie() -> None:
    html = Client().get("/privacy/").content.decode()
    assert "recognises this browser" in html
