import json
from datetime import timedelta

import pytest
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from tests.conftest import record_reauthentication
from thelist.accounts import gdpr, tasks
from thelist.accounts.models import DataExport
from thelist.core.models import SiteSetting

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


@pytest.fixture
def owner(make_user, make_list, make_movie, passkey_for):  # type: ignore[no-untyped-def]
    user = make_user("me@example.com")
    user.display_name = "Me"
    user.save()
    passkey_for(user)
    make_list(user, "Mine", movies=[make_movie(1, "Alien")], description="desc")
    user.lists.get().items.update(note="scary")
    return user


def _client(user) -> Client:  # type: ignore[no-untyped-def]
    """Signed in and recently re-authenticated: exports require it."""
    c = Client()
    c.force_login(user)
    return record_reauthentication(c, user)


def test_export_contains_own_data(owner) -> None:
    SocialAccount.objects.create(user=owner, provider="github", uid="77")
    data = gdpr.build_export(owner)
    assert data["profile"]["email"] == "me@example.com"
    assert data["profile"]["display_name"] == "Me"
    assert data["profile"]["email_addresses"][0]["verified"] is True
    assert data["sign_in_methods"]["providers"] == [
        {
            "provider": "github",
            "uid": "77",
            "date_joined": data["sign_in_methods"]["providers"][0]["date_joined"],
        }
    ]
    assert data["sign_in_methods"]["passkeys"][0]["name"] == "test key"
    assert data["policy_acceptances"][0]["version"]
    [lst] = data["lists"]
    assert lst["title"] == "Mine" and lst["description"] == "desc"
    assert lst["hidden_at"] is None and lst["hidden_reason"] == ""
    assert lst["url"].endswith(owner.lists.get().get_absolute_url())
    assert lst["items"][0]["title"] == "Alien" and lst["items"][0]["note"] == "scary"
    assert lst["items"][0]["tmdb_id"] == 1
    assert data["reports_made"] == []
    json.dumps(data)  # serialisable


def test_export_has_no_secrets(owner) -> None:
    Authenticator.objects.create(
        user=owner, type=Authenticator.Type.TOTP, data={"secret": "TOTP-SECRET-XYZ"}
    )
    Authenticator.objects.create(
        user=owner,
        type=Authenticator.Type.RECOVERY_CODES,
        data={"seed": "RECOVERY-SEED-XYZ", "used_mask": 0},
    )
    app = SocialApp.objects.create(provider="github", name="gh", client_id="c", secret="APP-SECRET")
    account = SocialAccount.objects.create(user=owner, provider="github", uid="9")
    SocialToken.objects.create(app=app, account=account, token="OAUTH-TOKEN-XYZ")
    blob = json.dumps(gdpr.build_export(owner))
    for secret in ("TOTP-SECRET-XYZ", "RECOVERY-SEED-XYZ", "OAUTH-TOKEN-XYZ", "APP-SECRET"):
        assert secret not in blob
    assert '"password"' not in blob and "session" not in blob.lower()


def test_export_excludes_other_users(owner, make_user, make_list) -> None:
    make_list(make_user("other@example.com"), "Not Mine")
    blob = json.dumps(gdpr.build_export(owner))
    assert "Not Mine" not in blob and "other@example.com" not in blob


def test_export_flow_pending_then_ready(
    owner, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    c = _client(owner)
    with django_capture_on_commit_callbacks(execute=True):
        r = c.post("/accounts/export/", headers={"HX-Request": "true"})
    assert r.status_code == 200
    export = DataExport.objects.get(user=owner)
    assert export.status == DataExport.Status.PENDING
    assert 'hx-trigger="every 3s"' in r.content.decode()
    jobs = [
        j
        for j in procrastinate_app.connector.jobs.values()
        if j["task_name"] == "accounts.export_data"
    ]
    assert jobs[0]["args"] == {"export_id": export.pk}
    tasks.export_data(export_id=export.pk)
    export.refresh_from_db()
    assert export.status == DataExport.Status.READY and export.ready_at is not None
    assert export.expires_at - export.created_at == timedelta(days=7)
    status = c.get("/accounts/export/status/").content.decode()
    assert f"/accounts/export/{export.pk}/download/" in status and "every 3s" not in status
    r = c.get(f"/accounts/export/{export.pk}/download/")
    assert r.status_code == 200 and r["Content-Type"] == "application/json"
    assert r["Content-Disposition"].startswith('attachment; filename="thelist-export-')
    assert "no-store" in r["Cache-Control"]
    assert json.loads(r.content)["lists"][0]["title"] == "Mine"


def test_download_owner_only_and_expiry(owner, make_user) -> None:
    export = DataExport.objects.create(user=owner)
    tasks.export_data(export_id=export.pk)
    url = f"/accounts/export/{export.pk}/download/"
    assert _client(make_user("x@example.com")).get(url).status_code == 404
    assert Client().get(url).status_code == 302
    DataExport.objects.filter(pk=export.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    assert _client(owner).get(url).status_code == 404


def test_pending_export_not_downloadable(owner) -> None:
    export = DataExport.objects.create(user=owner)
    assert _client(owner).get(f"/accounts/export/{export.pk}/download/").status_code == 404


def test_prune_exports_deletes_expired(owner) -> None:
    old = DataExport.objects.create(user=owner)
    DataExport.objects.filter(pk=old.pk).update(expires_at=timezone.now() - timedelta(hours=1))
    fresh = DataExport.objects.create(user=owner)
    tasks.prune_exports(timestamp=0)
    assert list(DataExport.objects.values_list("pk", flat=True)) == [fresh.pk]


def test_export_rate_limited(owner) -> None:
    SiteSetting.objects.update_or_create(key="ratelimit.export", defaults={"value": "1/h"})
    c = _client(owner)
    assert c.post("/accounts/export/", headers={"HX-Request": "true"}).status_code == 200
    assert c.post("/accounts/export/", headers={"HX-Request": "true"}).status_code == 429
    assert DataExport.objects.filter(user=owner).count() == 1


def test_failed_export_marks_failed(owner, monkeypatch) -> None:
    export = DataExport.objects.create(user=owner)
    monkeypatch.setattr(tasks, "build_export", lambda user: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        tasks.export_data(export_id=export.pk)
    export.refresh_from_db()
    assert export.status == DataExport.Status.FAILED


def test_jobs_for_deleted_user_or_list_are_noops(owner) -> None:
    export = DataExport.objects.create(user=owner)
    pk = export.pk
    gdpr.delete_account(owner)
    assert not DataExport.objects.filter(pk=pk).exists()
    tasks.export_data(export_id=pk)


def test_settings_page_has_export_button(owner) -> None:
    html = _client(owner).get("/accounts/").content.decode()
    assert 'hx-post="/accounts/export/"' in html
