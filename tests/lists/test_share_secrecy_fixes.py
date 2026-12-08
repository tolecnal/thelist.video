"""Security review fixes: share-link secrecy, moderation and token handling."""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.test import Client

from thelist.lists import moderation
from thelist.lists.models import MovieList, WatchSession

pytestmark = pytest.mark.django_db
V = MovieList.Visibility


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def viewer(make_user):  # type: ignore[no-untyped-def]
    return make_user("viewer@example.com")


@pytest.fixture
def admin_client(make_user, passkey_for, mfa_login, settings) -> Client:  # type: ignore[no-untyped-def]
    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    passkey_for(admin)
    return mfa_login(Client(), admin)


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(user)
    return c


# ---- Deleting a watch checklist must not hand a non-owner the current link


def _delete_location(viewer, lst, via_token: str = "") -> str:  # type: ignore[no-untyped-def]
    session = WatchSession.objects.create(user=viewer, list=lst, name="Run", via_token=via_token)
    r = _as(viewer).post(f"/lists/watch/{session.pk}/delete/")
    assert r.status_code == 302
    assert not WatchSession.objects.filter(pk=session.pk).exists()
    return str(r["Location"])


def test_delete_checklist_after_token_regenerated_hides_new_token(owner, viewer, make_list) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, visibility=V.UNLISTED)
    old = lst.share_token
    lst.regenerate_token()
    lst.refresh_from_db()
    location = _delete_location(viewer, lst, via_token=old)
    assert lst.share_token not in location and "/u/" not in location


def test_delete_checklist_after_public_list_unlisted_hides_token(owner, viewer, make_list) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner)
    lst.visibility = V.UNLISTED
    lst.save()
    location = _delete_location(viewer, lst)
    assert lst.share_token not in location and "/u/" not in location


def test_delete_checklist_on_private_list_hides_slug(owner, viewer, make_list) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Secret title here", visibility=V.PRIVATE)
    location = _delete_location(viewer, lst)
    assert lst.slug not in location and lst.short_id not in location


def test_delete_checklist_on_hidden_list_hides_slug(owner, viewer, make_list) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Hidden by moderator")
    moderation.hide_list(lst, "spam")
    location = _delete_location(viewer, lst)
    assert lst.slug not in location


def test_delete_checklist_still_returns_to_visible_list(owner, viewer, make_list) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, visibility=V.UNLISTED)
    location = _delete_location(viewer, lst, via_token=lst.share_token)
    assert location.startswith(f"/u/{lst.share_token}/")
    pub = make_list(owner, "Public one")
    assert _delete_location(viewer, pub).startswith(pub.get_absolute_url())


# ---- Moderation cannot be undone by cloning


def test_owner_cannot_clone_hidden_list(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Spammy", movies=[make_movie(1)])
    moderation.hide_list(lst, "spam")
    r = _as(owner).post(lst.get_absolute_url() + "clone/")
    assert r.status_code == 404
    assert MovieList.objects.filter(owner=owner).count() == 1


# ---- Malformed share tokens are a 404, never a 500


@pytest.mark.parametrize("suffix", ["", "card.jpg", "export/"])
def test_nul_byte_token_is_404(suffix: str) -> None:
    assert Client().get(f"/u/%00/{suffix}").status_code == 404


def test_non_ascii_token_is_404(owner, viewer, make_list) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, visibility=V.UNLISTED)
    session = WatchSession.objects.create(user=viewer, list=lst, name="Run")
    r = _as(viewer).post(f"/lists/watch/{session.pk}/rename/", {"name": "x", "share_token": "é"})
    assert r.status_code == 404


def test_non_ascii_token_url_is_404() -> None:
    assert Client().get("/u/%C3%A9/").status_code == 404


# ---- Profiles only for people with something public


def test_profile_of_suspended_user_is_404(owner, make_list) -> None:  # type: ignore[no-untyped-def]
    make_list(owner, "Public list")
    moderation.suspend_user(owner, "abuse")
    assert Client().get(f"/p/{owner.pk}/").status_code == 404


def test_profile_without_public_lists_is_404(owner, make_list) -> None:  # type: ignore[no-untyped-def]
    make_list(owner, "Only private", visibility=V.PRIVATE)
    assert Client().get(f"/p/{owner.pk}/").status_code == 404


def test_profile_with_public_list_still_shown(owner, make_list) -> None:  # type: ignore[no-untyped-def]
    make_list(owner, "Public list")
    assert Client().get(f"/p/{owner.pk}/").status_code == 200


# ---- The admin never links staff to a list's page (the slug comes from its title)


def test_admin_has_no_view_on_site_for_lists(owner, make_list, admin_client) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Private plans", visibility=V.PRIVATE)
    html = admin_client.get(f"/admin/lists/movielist/{lst.pk}/change/").content.decode()
    assert "viewsitelink" not in html and lst.slug not in html
    ct = ContentType.objects.get_for_model(MovieList)
    r = admin_client.get(f"/admin/r/{ct.pk}/{lst.pk}/")
    assert r.status_code == 404
