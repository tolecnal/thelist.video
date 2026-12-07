import pytest
from django.contrib.auth.signals import user_logged_in

from thelist.accounts.models import AdminAllowlistEntry

ADMIN = "boss@example.com"


@pytest.mark.django_db
def test_anonymous_gets_404_not_login_form(client) -> None:
    assert client.get("/admin/").status_code == 404
    assert client.get("/admin/login/").status_code == 404
    assert client.get("/admin/accounts/user/").status_code == 404


@pytest.mark.django_db
def test_regular_user_gets_404(client, user) -> None:
    client.force_login(user)
    assert client.get("/admin/").status_code == 404


@pytest.mark.django_db
def test_allowlisted_without_mfa_gets_404(client, make_user, settings) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    client.force_login(make_user(ADMIN))
    assert client.get("/admin/").status_code == 404


@pytest.mark.django_db
def test_allowlisted_with_mfa_gets_in(client, make_user, passkey_for, mfa_login, settings) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    passkey_for(u)
    mfa_login(client, u)
    assert client.get("/admin/").status_code == 200
    assert client.get("/admin/accounts/user/").status_code == 200


@pytest.mark.django_db
def test_allowlist_is_case_insensitive(client, make_user, passkey_for, mfa_login, settings) -> None:
    settings.ADMIN_EMAILS = ["Boss@Example.com"]
    u = make_user(ADMIN)
    passkey_for(u)
    mfa_login(client, u)
    assert client.get("/admin/").status_code == 200


@pytest.mark.django_db
def test_db_allowlist_entry_grants_access(client, make_user, passkey_for, mfa_login) -> None:
    AdminAllowlistEntry.objects.create(email="db-admin@example.com")
    u = make_user("db-admin@example.com")
    passkey_for(u)
    mfa_login(client, u)
    assert client.get("/admin/").status_code == 200


@pytest.mark.django_db
def test_unverified_email_is_not_admin(client, make_user, passkey_for, settings) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN, verified=False)
    passkey_for(u)
    client.force_login(u)
    assert client.get("/admin/").status_code == 404


@pytest.mark.django_db
def test_removal_from_allowlist_takes_effect_next_request(
    client, make_user, passkey_for, mfa_login, settings
) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    passkey_for(u)
    mfa_login(client, u)
    assert client.get("/admin/").status_code == 200
    settings.ADMIN_EMAILS = []
    assert client.get("/admin/").status_code == 404


@pytest.mark.django_db
def test_login_syncs_staff_flag(make_user, passkey_for, settings, rf) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    passkey_for(u)
    user_logged_in.send(sender=type(u), request=rf.get("/"), user=u)
    u.refresh_from_db()
    assert u.is_staff and u.is_superuser


@pytest.mark.django_db
def test_login_revokes_staff_flag(make_user, settings, rf) -> None:
    settings.ADMIN_EMAILS = []
    u = make_user(ADMIN)
    u.is_staff = u.is_superuser = True
    u.save()
    user_logged_in.send(sender=type(u), request=rf.get("/"), user=u)
    u.refresh_from_db()
    assert not u.is_staff and not u.is_superuser


def test_admin_emails_setting_from_env() -> None:
    from tests.conftest import PROD_DB, load_settings

    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "ADMIN_EMAILS": "A@Example.com, b@example.com",
        },
        code="import django; django.setup(); from django.conf import settings as s; "
        "print(','.join(s.ADMIN_EMAILS))",
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "a@example.com,b@example.com"


def _flags(user) -> tuple[bool, bool]:  # type: ignore[no-untyped-def]
    user.refresh_from_db()
    return user.is_staff, user.is_superuser


@pytest.mark.django_db
def test_flags_need_mfa(make_user, settings, rf) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    user_logged_in.send(sender=type(u), request=rf.get("/"), user=u)
    assert _flags(u) == (False, False)


@pytest.mark.django_db
def test_flags_cleared_when_mfa_removed(make_user, passkey_for, settings, rf) -> None:
    from allauth.mfa import signals

    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    key = passkey_for(u)
    signals.authenticator_added.send(
        sender=type(key), request=rf.get("/"), user=u, authenticator=key
    )
    assert _flags(u) == (True, True)
    key.delete()
    signals.authenticator_removed.send(
        sender=type(key), request=rf.get("/"), user=u, authenticator=key
    )
    assert _flags(u) == (False, False)


@pytest.mark.django_db
def test_flags_follow_allowlist_entry(make_user, passkey_for) -> None:
    u = make_user("db-admin@example.com")
    passkey_for(u)
    entry = AdminAllowlistEntry.objects.create(email="DB-Admin@example.com")
    assert _flags(u) == (True, True)
    entry.delete()
    assert _flags(u) == (False, False)


@pytest.mark.django_db
def test_gate_sets_flags_for_late_allowlisted_user(
    client, make_user, passkey_for, mfa_login, settings
) -> None:
    u = make_user(ADMIN)
    passkey_for(u)
    mfa_login(client, u)
    settings.ADMIN_EMAILS = [ADMIN]  # allowlisted after signing in
    assert _flags(u) == (False, False)
    assert client.get("/admin/").status_code == 200
    assert _flags(u) == (True, True)


@pytest.mark.django_db
def test_periodic_sync_clears_stale_flags(make_user, passkey_for, settings) -> None:
    from thelist.accounts.tasks import sync_staff_flags

    settings.ADMIN_EMAILS = []
    stale = make_user(ADMIN)
    stale.is_staff = stale.is_superuser = True
    stale.save()
    settings.ADMIN_EMAILS = ["new-admin@example.com"]
    fresh = make_user("new-admin@example.com")
    passkey_for(fresh)
    sync_staff_flags(timestamp=0)
    assert _flags(stale) == (False, False)
    assert _flags(fresh) == (True, True)


@pytest.mark.django_db
def test_admin_cannot_set_passwords(client, make_user, passkey_for, mfa_login, settings) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    passkey_for(u)
    mfa_login(client, u)
    other = make_user("someone@example.com")
    assert client.get(f"/admin/accounts/user/{other.pk}/change/").status_code == 200
    assert client.get(f"/admin/accounts/user/{other.pk}/password/").status_code == 404


def _db_admin(make_user, passkey_for, email="a@example.com"):  # type: ignore[no-untyped-def]
    u = make_user(email)
    passkey_for(u)
    entry = AdminAllowlistEntry.objects.create(email=email)
    assert _flags(u) == (True, True)
    return u, entry


@pytest.mark.django_db
def test_allowlist_email_change_resyncs_old_user(make_user, passkey_for) -> None:
    u, entry = _db_admin(make_user, passkey_for)
    entry.email = "b@example.com"
    entry.save()
    assert _flags(u) == (False, False)


@pytest.mark.django_db
def test_email_unverified_drops_flags(make_user, passkey_for) -> None:
    from allauth.account.models import EmailAddress

    u, _ = _db_admin(make_user, passkey_for)
    address = EmailAddress.objects.get(user=u, email="a@example.com")
    address.verified = False
    address.save()
    assert _flags(u) == (False, False)


@pytest.mark.django_db
def test_email_deleted_drops_flags(make_user, passkey_for) -> None:
    from allauth.account.models import EmailAddress

    u, _ = _db_admin(make_user, passkey_for)
    EmailAddress.objects.filter(user=u).delete()
    assert _flags(u) == (False, False)


@pytest.mark.django_db
def test_authenticator_deleted_in_admin_drops_flags(make_user, passkey_for) -> None:
    from allauth.mfa.models import Authenticator

    u, _ = _db_admin(make_user, passkey_for)
    for authenticator in Authenticator.objects.filter(user=u):
        authenticator.delete()  # as Django admin's delete view does, one object at a time
    assert _flags(u) == (False, False)
