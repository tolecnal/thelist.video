from pathlib import Path

import pytest
from django.test import Client

from thelist.lists import moderation, tasks
from thelist.lists.models import MovieList

pytestmark = pytest.mark.django_db
V = MovieList.Visibility
HX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _media(settings, tmp_path) -> Path:
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    if user is not None:
        c.force_login(user)
    return c


def _og_files(root: Path, lst: MovieList) -> list[Path]:
    return list((root / "og").glob(f"{lst.short_id}-*")) if (root / "og").exists() else []


def test_hidden_list_404_for_others_notice_for_owner(owner, make_user, make_list) -> None:
    lst = make_list(owner, "Bad List")
    moderation.hide_list(lst, "Spam links")
    for viewer in (None, make_user("x@example.com")):
        assert _as(viewer).get(lst.get_absolute_url()).status_code == 404
    unl = make_list(owner, "Bad Unlisted", visibility=V.UNLISTED)
    moderation.hide_list(unl, "Spam")
    assert Client().get(unl.share_url()).status_code == 404
    r = _as(owner).get(lst.get_absolute_url())
    assert r.status_code == 200
    html = r.content.decode()
    assert "hidden by moderation" in html and "Spam links" in html
    assert "og:title" not in html


def test_hidden_list_out_of_sitemap_home_profile_movie_page(owner, make_list, make_movie) -> None:
    m = make_movie(1, "Shared")
    lst = make_list(owner, "HIDDEN-TITLE", movies=[m])
    moderation.hide_list(lst, "x")
    for url in ("/", f"/p/{owner.pk}/", m.get_absolute_url(), "/sitemap.xml"):
        assert "HIDDEN-TITLE" not in Client().get(url).content.decode(), url
        assert lst.short_id not in Client().get(url).content.decode(), url


def test_hide_deletes_og_and_render_skips_hidden(owner, make_list, _media) -> None:
    lst = make_list(owner)
    tasks.render_og(list_id=lst.pk)
    assert _og_files(_media, lst)
    moderation.hide_list(lst, "x")
    assert not _og_files(_media, lst)
    lst.refresh_from_db()
    assert lst.hidden_at is not None and lst.og_image == ""
    tasks.render_og(list_id=lst.pk)
    assert not _og_files(_media, lst)


def test_unhide_restores_and_queues_og(
    owner, make_list, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    lst = make_list(owner)
    moderation.hide_list(lst, "x")
    with django_capture_on_commit_callbacks(execute=True):
        moderation.unhide_list(lst)
    lst.refresh_from_db()
    assert lst.hidden_at is None and lst.hidden_reason == ""
    assert Client().get(lst.get_absolute_url()).status_code == 200
    jobs = [
        j for j in procrastinate_app.connector.jobs.values() if j["task_name"] == "lists.render_og"
    ]
    assert [j["args"]["list_id"] for j in jobs] == [lst.pk]


def test_suspended_user_lists_invisible_everywhere(
    owner, make_user, make_list, make_movie, _media
) -> None:
    m = make_movie(1, "Shared")
    pub = make_list(owner, "SUSP-PUBLIC", movies=[m])
    unl = make_list(owner, "SUSP-UNLISTED", visibility=V.UNLISTED, movies=[m])
    make_list(owner, "SUSP-PRIVATE", visibility=V.PRIVATE)
    for lst in (pub, unl):
        tasks.render_og(list_id=lst.pk)
    moderation.suspend_user(owner, "Abuse")
    other = make_user("x@example.com")
    for viewer in (None, other):
        c = _as(viewer)
        assert c.get(pub.get_absolute_url()).status_code == 404
        assert c.get(unl.share_url()).status_code == 404
        for url in ("/", f"/p/{owner.pk}/", m.get_absolute_url(), "/sitemap.xml"):
            assert "SUSP-" not in c.get(url).content.decode(), url
    assert not _og_files(_media, pub) and not _og_files(_media, unl)
    tasks.render_og(list_id=pub.pk)
    assert not _og_files(_media, pub)


def test_suspended_user_reaches_only_settings_export_delete(owner, make_list, make_movie) -> None:
    lst = make_list(owner, movies=[make_movie(1)])
    item = lst.items.get()
    moderation.suspend_user(owner, "Abuse")
    c = _as(owner)
    for url in (
        "/",
        "/lists/new/",
        lst.get_absolute_url(),
        lst.get_absolute_url() + "edit/",
        "/movies/search/?q=x",
    ):
        r = c.get(url)
        assert r.status_code == 302 and r["Location"] == "/accounts/", url
    base = f"/lists/{lst.short_id}"
    for url, data in (
        (f"{base}/items/", {"tmdb_id": 1}),
        (f"{base}/items/order/", {"item": [item.pk]}),
        (f"{base}/items/{item.pk}/move/", {"direction": "up"}),
        (f"{base}/items/{item.pk}/remove/", {}),
        (f"{base}/items/{item.pk}/note/", {"note": "x"}),
    ):
        r = c.post(url, data, headers=HX)
        assert r.status_code == 403 and r["HX-Redirect"] == "/accounts/", url
    assert lst.items.count() == 1
    settings_page = c.get("/accounts/")
    assert settings_page.status_code == 200
    assert (
        "suspended" in settings_page.content.decode() and "Abuse" in settings_page.content.decode()
    )
    assert c.post("/accounts/export/", headers=HX).status_code == 200
    assert c.get("/accounts/delete/").status_code in (200, 302)
    assert c.get("/privacy/").status_code == 200


def test_suspend_and_restore_send_email(
    owner, make_list, mailoutbox, django_capture_on_commit_callbacks, settings
) -> None:
    settings.SITE_URL = "https://example.test"
    with django_capture_on_commit_callbacks(execute=True):
        moderation.suspend_user(owner, "Repeated spam")
    [msg] = mailoutbox
    assert msg.to == ["owner@example.com"]
    assert msg.subject == "Your thelist.video account has been suspended"
    assert "Repeated spam" in msg.body and "https://example.test/accounts/" in msg.body
    assert "download" in msg.body.lower() and "delete" in msg.body.lower()
    with django_capture_on_commit_callbacks(execute=True):
        moderation.unsuspend_user(owner)
    assert mailoutbox[1].subject == "Your thelist.video account has been restored"


def test_unsuspend_restores_lists(owner, make_list) -> None:
    lst = make_list(owner)
    moderation.suspend_user(owner, "x")
    moderation.unsuspend_user(owner)
    owner.refresh_from_db()
    assert owner.suspended_at is None and not owner.is_suspended
    assert Client().get(lst.get_absolute_url()).status_code == 200
    assert lst.title in Client().get("/").content.decode()


def test_owner_view_of_hidden_list_not_cacheable(owner, make_list) -> None:
    lst = make_list(owner)
    moderation.hide_list(lst, "x")
    r = _as(owner).get(lst.get_absolute_url())
    assert "no-store" in r["Cache-Control"] and r["X-Robots-Tag"] == "noindex, nofollow"


def test_suspended_user_can_reach_passkey_reauthentication(owner) -> None:
    moderation.suspend_user(owner, "x")
    r = _as(owner).get("/accounts/2fa/webauthn/reauthenticate/")
    assert not (r.status_code == 302 and r["Location"] == "/accounts/")


def test_suspended_user_cannot_change_display_name(owner) -> None:
    moderation.suspend_user(owner, "x")
    _as(owner).post("/accounts/", {"display_name": "Spam Name"})
    owner.refresh_from_db()
    assert owner.display_name != "Spam Name"


def test_sitemap_skips_movies_only_in_moderated_lists(
    owner, make_user, make_list, make_movie
) -> None:
    hidden_only = make_movie(901, "Only Hidden")
    suspended_only = make_movie(902, "Only Suspended")
    shared = make_movie(903, "Also Normal")
    moderation.hide_list(make_list(owner, "Hidden", movies=[hidden_only, shared]), "x")
    banned = make_user("banned@example.com")
    make_list(banned, "Banned", movies=[suspended_only])
    moderation.suspend_user(banned, "x")
    make_list(make_user("fine@example.com"), "Fine", movies=[shared])
    xml = Client().get("/sitemap.xml").content.decode()
    assert hidden_only.get_absolute_url() not in xml
    assert suspended_only.get_absolute_url() not in xml
    assert shared.get_absolute_url() in xml


def test_moderation_subjects_translatable(
    owner, mailoutbox, django_capture_on_commit_callbacks
) -> None:
    from unittest import mock

    with (
        mock.patch.object(moderation, "_", side_effect=lambda text: f"[t] {text}"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        moderation.suspend_user(owner, "x")
        moderation.unsuspend_user(owner)
    assert [m.subject for m in mailoutbox] == [
        "[t] Your thelist.video account has been suspended",
        "[t] Your thelist.video account has been restored",
    ]
