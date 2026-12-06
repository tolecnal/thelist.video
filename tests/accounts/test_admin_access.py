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
def test_allowlisted_with_mfa_gets_in(client, make_user, passkey_for, settings) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    passkey_for(u)
    client.force_login(u)
    assert client.get("/admin/").status_code == 200
    assert client.get("/admin/accounts/user/").status_code == 200


@pytest.mark.django_db
def test_allowlist_is_case_insensitive(client, make_user, passkey_for, settings) -> None:
    settings.ADMIN_EMAILS = ["Boss@Example.com"]
    u = make_user(ADMIN)
    passkey_for(u)
    client.force_login(u)
    assert client.get("/admin/").status_code == 200


@pytest.mark.django_db
def test_db_allowlist_entry_grants_access(client, make_user, passkey_for) -> None:
    AdminAllowlistEntry.objects.create(email="db-admin@example.com")
    u = make_user("db-admin@example.com")
    passkey_for(u)
    client.force_login(u)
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
    client, make_user, passkey_for, settings
) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    passkey_for(u)
    client.force_login(u)
    assert client.get("/admin/").status_code == 200
    settings.ADMIN_EMAILS = []
    assert client.get("/admin/").status_code == 404


@pytest.mark.django_db
def test_login_syncs_staff_flag(make_user, settings, rf) -> None:
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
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
