"""Security review fixes: re-authentication, notifications, abandoned sign-ups, cookies."""

from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from allauth.core.exceptions import ReauthenticationRequired
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.utils import timezone

from thelist.accounts.middleware import GOOGLE_HINT_COOKIE
from thelist.accounts.models import DataExport, User

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> None:
    cache.clear()  # allauth's per-user limits live in Valkey and outlast a test run


def _signed_in(user) -> Client:  # type: ignore[no-untyped-def]
    """Signed in, but without a recent authentication (e.g. a borrowed session)."""
    c = Client()
    c.force_login(user)
    return c


# ---- Changing how you sign in needs a fresh re-authentication


def test_add_email_requires_reauthentication(user) -> None:  # type: ignore[no-untyped-def]
    before = EmailAddress.objects.filter(user=user).count()
    r = _signed_in(user).post("/accounts/email/", {"action_add": "", "email": "new@example.com"})
    assert r.status_code == 302 and "/accounts/reauthenticate/" in r["Location"]
    assert EmailAddress.objects.filter(user=user).count() == before


def test_add_email_allowed_after_reauthentication(user, fresh_login) -> None:  # type: ignore[no-untyped-def]
    client = fresh_login(user)
    r = client.post("/accounts/email/", {"action_add": "", "email": "new@example.com"})
    # Verification by code: the address is added once its code is entered.
    assert r.status_code == 302 and r["Location"] == "/accounts/confirm-email/"


def test_connecting_a_social_account_requires_reauthentication(user) -> None:  # type: ignore[no-untyped-def]
    from allauth.account.internal.flows.reauthentication import (
        raise_if_reauthentication_required,
    )

    request = RequestFactory().get("/")
    request.user = user
    request.session = SessionStore()
    with pytest.raises(ReauthenticationRequired):
        raise_if_reauthentication_required(request, app="allauth.socialaccount")


def test_reauthentication_offers_password_mfa_and_code() -> None:
    from allauth.account import app_settings

    assert frozenset({"password", "mfa", "code"}) == app_settings.REAUTHENTICATION_METHODS


# ---- Account changes are announced to the account's address


def test_removing_an_email_notifies_the_primary_address(user, fresh_login) -> None:  # type: ignore[no-untyped-def]
    EmailAddress.objects.create(user=user, email="second@example.com", verified=True)
    client = fresh_login(user)
    mail.outbox.clear()
    client.post("/accounts/email/", {"action_remove": "", "email": "second@example.com"})
    assert not EmailAddress.objects.filter(email="second@example.com").exists()
    assert [m.to for m in mail.outbox] == [[user.email]]


# ---- Data export needs a fresh re-authentication


def test_export_requires_reauthentication(user) -> None:  # type: ignore[no-untyped-def]
    client = _signed_in(user)
    r = client.post("/accounts/export/")
    assert r.status_code == 302 and "/accounts/reauthenticate/" in r["Location"]
    assert client.get(r["Location"]).status_code == 200
    assert not DataExport.objects.filter(user=user).exists()


def test_export_download_requires_reauthentication(user) -> None:  # type: ignore[no-untyped-def]
    export = DataExport.objects.create(user=user, status=DataExport.Status.READY)
    client = _signed_in(user)
    r = client.get(f"/accounts/export/{export.pk}/download/")
    assert r.status_code == 302 and "/accounts/reauthenticate/" in r["Location"]
    assert client.get(r["Location"]).status_code == 200


# ---- Password reset/change/set pages enforce auth, privacy headers and no-enumeration


@pytest.mark.parametrize("path", ["/accounts/password/set/", "/accounts/password/change/"])
def test_password_manage_pages_require_login(path: str) -> None:
    r = Client().get(path)
    assert r.status_code == 302 and r["Location"].startswith("/accounts/login/")


def test_password_reset_unknown_email_sends_no_mail() -> None:
    mail.outbox.clear()
    r = Client().post("/accounts/password/reset/", {"email": "someone@example.com"})
    assert r.status_code == 302 and mail.outbox == []
    assert "no-store" in r.get("Cache-Control", "")
    assert r.get("X-Robots-Tag") == "noindex, nofollow"


# ---- Abandoned sign-ups are removed


def _aged(user: User, minutes: int) -> User:
    User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(minutes=minutes))
    return user


def test_prune_removes_old_unverified_signups(make_user) -> None:  # type: ignore[no-untyped-def]
    from thelist.accounts.tasks import prune_unverified_users

    stale = _aged(make_user("squatted@example.com", verified=False), 45)
    fresh = _aged(make_user("just-now@example.com", verified=False), 10)
    real = _aged(make_user("real@example.com"), 45)
    prune_unverified_users(timestamp=0)
    assert not User.objects.filter(pk=stale.pk).exists()
    assert User.objects.filter(pk__in=[fresh.pk, real.pk]).count() == 2


def test_prune_keeps_unverified_users_with_a_way_to_sign_in(make_user, passkey_for) -> None:  # type: ignore[no-untyped-def]
    from allauth.socialaccount.models import SocialAccount

    from thelist.accounts.tasks import prune_unverified_users

    with_key = _aged(make_user("key@example.com", verified=False), 45)
    passkey_for(with_key)
    with_social = _aged(make_user("gh@example.com", verified=False), 45)
    SocialAccount.objects.create(user=with_social, provider="github", uid="7")
    prune_unverified_users(timestamp=0)
    assert User.objects.filter(pk__in=[with_key.pk, with_social.pk]).count() == 2


# ---- Deleting the account forgets the Google sign-in hint on this device


def test_delete_account_clears_google_hint(user, fresh_login) -> None:  # type: ignore[no-untyped-def]
    client = fresh_login(user)
    client.cookies[GOOGLE_HINT_COOKIE] = user.email
    r = client.post("/accounts/delete/", {"confirm": "yes"})
    assert r.status_code == 302
    cookie = r.cookies[GOOGLE_HINT_COOKIE]
    assert cookie.value == "" and cookie["max-age"] == 0


# ---- Pages that show the signed-in person's details are never stored


@pytest.mark.parametrize(
    "path", ["/accounts/", "/accounts/email/", "/accounts/2fa/", "/accounts/export/status/"]
)
def test_account_pages_are_not_stored(user, path: str) -> None:  # type: ignore[no-untyped-def]
    r = _signed_in(user).get(path)
    assert r.status_code in (200, 204)
    assert "no-store" in r.get("Cache-Control", "") and "private" in r["Cache-Control"]


def test_my_lists_fragment_is_not_stored(user, make_movie) -> None:  # type: ignore[no-untyped-def]
    make_movie(603)
    r = _signed_in(user).get("/movies/603/my-lists/")
    assert r.status_code == 200
    assert "no-store" in r.get("Cache-Control", "")


# ---- Expired sessions are purged


def test_clear_expired_sessions() -> None:
    from thelist.accounts.tasks import clear_expired_sessions

    old = SessionStore()
    old.create()
    Session.objects.filter(session_key=old.session_key).update(
        expire_date=timezone.now() - timedelta(days=1)
    )
    live = SessionStore()
    live.create()
    clear_expired_sessions(timestamp=0)
    assert not Session.objects.filter(session_key=old.session_key).exists()
    assert Session.objects.filter(session_key=live.session_key).exists()


def test_export_button_navigates_to_reauthentication(user) -> None:  # type: ignore[no-untyped-def]
    """The button is an htmx POST: it must leave the page, not swap the form into #export."""
    client = _signed_in(user)
    r = client.post("/accounts/export/", headers={"HX-Request": "true"})
    assert r.status_code == 200 and r.content == b""
    assert r["HX-Redirect"].startswith("/accounts/reauthenticate/code/?next=")
    assert client.get(r["HX-Redirect"]).status_code == 200
    assert not DataExport.objects.filter(user=user).exists()


def test_export_after_reauthentication_starts(user, fresh_login) -> None:  # type: ignore[no-untyped-def]
    r = fresh_login(user).post("/accounts/export/", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "HX-Redirect" not in r
    assert DataExport.objects.filter(user=user).count() == 1


def test_account_already_exists_email_includes_login_and_reset_links() -> None:
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    body = render_to_string(
        "account/email/account_already_exists_message.txt",
        {
            "password_reset_url": "https://thelist.video/accounts/password/reset/",
            "current_site": SimpleNamespace(domain="thelist.video"),
        },
    )
    assert "https://thelist.video/accounts/password/reset/" in body
    assert "https://thelist.video/accounts/login/" in body


def test_admin_view_on_site_blocks_plus_and_space_ct_id(
    settings, make_user, make_list, passkey_for, mfa_login
) -> None:  # type: ignore[no-untyped-def]
    from django.contrib.contenttypes.models import ContentType

    from thelist.lists.models import MovieList

    admin = make_user("admin@example.com")
    settings.ADMIN_EMAILS = [admin.email]
    passkey_for(admin)
    lst = make_list(admin, title="Private Secret", visibility=MovieList.Visibility.PRIVATE)
    ct = ContentType.objects.get_for_model(MovieList)
    c = mfa_login(Client(), admin)
    assert c.get(f"/admin/r/{ct.pk}/{lst.pk}/").status_code == 404
    assert c.get(f"/admin/r/+{ct.pk}/{lst.pk}/").status_code == 404
    assert c.get(f"/admin/r/%20{ct.pk}/{lst.pk}/").status_code == 404
    # "²".isdigit() is True but int("²") raises: a 404, never a 500.
    assert c.get(f"/admin/r/{ct.pk}\u00b2/{lst.pk}/").status_code == 404


def test_suspension_email_sets_reply_to_legal_contact(
    user, settings, django_capture_on_commit_callbacks
) -> None:  # type: ignore[no-untyped-def]
    from thelist.lists.moderation import suspend_user

    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        suspend_user(user, "spam")
    assert len(mail.outbox) == 1
    assert mail.outbox[0].reply_to == [settings.LEGAL_CONTACT_EMAIL]


def test_accounts_pages_set_no_store_and_noindex_even_anonymous() -> None:
    r = Client().get("/accounts/login/")
    assert "no-store" in r.get("Cache-Control", "")
    assert r.get("X-Robots-Tag") == "noindex, nofollow"


def test_google_oauth_scope_omits_unused_profile() -> None:
    from tests.conftest import PROD_DB, load_settings

    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "GOOGLE_CLIENT_ID": "id",
            "GOOGLE_CLIENT_SECRET": "sec",
        },
        code=(
            "import django; django.setup(); from django.conf import settings as s; "
            "print(','.join(s.SOCIALACCOUNT_PROVIDERS['google']['SCOPE']))"
        ),
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "openid,email"
