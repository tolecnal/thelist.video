from pathlib import Path

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import SESSION_KEY

from thelist.accounts import gdpr
from thelist.accounts.models import PolicyAcceptance, User
from thelist.catalog.models import Movie
from thelist.lists import tasks as list_tasks
from thelist.lists.models import ListItem, MovieList

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path) -> Path:
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def victim(make_user, make_list, make_movie, passkey_for):  # type: ignore[no-untyped-def]
    user = make_user("gone@example.com")
    passkey_for(user)
    SocialAccount.objects.create(user=user, provider="github", uid="42")
    make_list(user, "One", movies=[make_movie(1), make_movie(2)])
    make_list(user, "Two", movies=[Movie.objects.get(tmdb_id=1)])
    return user


def test_delete_requires_login_and_reauth(client, victim) -> None:
    assert client.get("/accounts/delete/").status_code == 302
    client.force_login(victim)
    r = client.post("/accounts/delete/", {"confirm": "yes"})
    assert r.status_code == 302 and r["Location"].startswith(
        "/accounts/2fa/webauthn/reauthenticate/"
    )
    assert User.objects.filter(pk=victim.pk).exists()


def test_delete_requires_confirm(fresh_login, victim) -> None:
    c = fresh_login(victim)
    r = c.post("/accounts/delete/", {})
    assert r.status_code == 200
    assert "Tick the box" in r.content.decode()
    assert User.objects.filter(pk=victim.pk).exists()


def test_delete_removes_everything(fresh_login, victim, _media) -> None:
    for lst in MovieList.objects.filter(owner=victim):
        list_tasks.render_og(list_id=lst.pk)
    og_files = list((_media / "og").iterdir())
    assert len(og_files) == 2
    c = fresh_login(victim)
    r = c.post("/accounts/delete/", {"confirm": "yes"})
    assert r.status_code == 302 and r["Location"] == "/"
    pk = victim.pk
    assert not User.objects.filter(pk=pk).exists()
    for model, field in (
        (MovieList, "owner_id"),
        (SocialAccount, "user_id"),
        (Authenticator, "user_id"),
        (EmailAddress, "user_id"),
        (PolicyAcceptance, "user_id"),
    ):
        assert not model.objects.filter(**{field: pk}).exists(), model
    assert not ListItem.objects.exists()
    assert list((_media / "og").iterdir()) == []
    assert SESSION_KEY not in c.session
    assert Movie.objects.count() == 2


def test_delete_keeps_other_users_data(fresh_login, victim, make_user, make_list) -> None:
    other = make_user("stays@example.com")
    kept = make_list(other, "Kept", movies=[Movie.objects.get(tmdb_id=1)])
    fresh_login(victim).post("/accounts/delete/", {"confirm": "yes"})
    assert User.objects.filter(pk=other.pk).exists()
    assert kept.items.count() == 1


def test_delete_racing_og_render_leaves_no_file(
    victim, monkeypatch, _media, django_capture_on_commit_callbacks
) -> None:
    lst = MovieList.objects.filter(owner=victim).first()
    real = list_tasks.delete_og_many
    calls = {"n": 0}

    def racing(targets):  # type: ignore[no-untyped-def]
        real(targets)
        calls["n"] += 1
        if calls["n"] == 1:  # a render lands right after the first cleanup
            (_media / "og").mkdir(exist_ok=True)
            (_media / "og" / f"{lst.short_id}-late.jpg").write_bytes(b"x")

    monkeypatch.setattr(gdpr, "delete_og_many", racing)
    with django_capture_on_commit_callbacks(execute=True):
        gdpr.delete_account(victim)
    assert not list((_media / "og").glob(f"{lst.short_id}-*"))


def test_render_task_for_deleted_list_is_noop(victim) -> None:
    lst = MovieList.objects.filter(owner=victim).first()
    pk = lst.pk
    gdpr.delete_account(victim)
    list_tasks.render_og(list_id=pk)


def test_settings_page_links_delete(fresh_login, victim) -> None:
    html = fresh_login(victim).get("/accounts/").content.decode()
    assert 'href="/accounts/delete/"' in html


def test_delete_account_lists_og_dir_once(
    victim, make_list, monkeypatch, django_capture_on_commit_callbacks
) -> None:
    from django.core.files.storage import default_storage

    make_list(victim, "Three")
    calls: list[str] = []
    real = default_storage.listdir

    def spy(path):  # type: ignore[no-untyped-def]
        calls.append(path)
        return real(path)

    monkeypatch.setattr(default_storage, "listdir", spy)
    with django_capture_on_commit_callbacks(execute=True):
        gdpr.delete_account(victim)
    assert len(calls) <= 2  # once before the delete, once in the sweep; not once per list
