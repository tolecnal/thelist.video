"""An unlisted list's share link reaches only its owner and people who presented that link.

Bookmarks, watch checklists, the diary and movie pages remember lists for a user. They must
not hand out the list's *current* link: the owner may have regenerated it to revoke access,
or the list may have been public when it was saved and unlisted since.
"""

import contextlib

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse

from thelist.lists.models import ListBookmark, MovieList, WatchSession

pytestmark = pytest.mark.django_db
V = MovieList.Visibility


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner-secrecy@example.com")


@pytest.fixture
def viewer(make_user):  # type: ignore[no-untyped-def]
    return make_user("viewer-secrecy@example.com")


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(user)
    return c


def _home(user) -> str:  # type: ignore[no-untyped-def]
    return _as(user).get(reverse("lists:home")).content.decode()


def _make_unlisted(lst: MovieList) -> None:
    lst.visibility = V.UNLISTED
    lst.save(update_fields=["visibility"])


def _watch(client: Client, lst: MovieList, movie, token: str = "") -> WatchSession:  # type: ignore[no-untyped-def]
    data = {"name": "Run"}
    if token:
        data["share_token"] = token
    r = client.post(reverse("lists:watch_create", kwargs={"short_id": lst.short_id}), data)
    assert r.status_code == 302
    session = WatchSession.objects.get(list=lst)
    toggle = {"movie_id": str(movie.pk)}
    if token:
        toggle["share_token"] = token
    r = client.post(reverse("lists:watch_toggle", kwargs={"session_id": session.pk}), toggle)
    assert r.status_code == 302
    return session


def test_bookmark_of_public_list_made_unlisted_does_not_reveal_link(owner, viewer, make_list):  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Turned unlisted")
    ListBookmark.objects.create(user=viewer, list=lst)
    _make_unlisted(lst)
    html = _home(viewer)
    assert f"/u/{lst.share_token}/" not in html
    assert "Turned unlisted" not in html


def test_bookmark_made_with_link_survives_until_link_is_regenerated(owner, viewer, make_list):  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Shared quietly", visibility=V.UNLISTED)
    c = _as(viewer)
    r = c.post(reverse("lists:bookmark_shared", kwargs={"token": lst.share_token}))
    assert r.status_code == 302
    assert f"/u/{lst.share_token}/" in _home(viewer)

    lst.regenerate_token()
    html = _home(viewer)
    assert f"/u/{lst.share_token}/" not in html
    assert "Shared quietly" not in html


def test_diary_and_movie_page_hide_link_of_list_made_unlisted(owner, viewer, make_list, make_movie):  # type: ignore[no-untyped-def]
    movie = make_movie(4242, "Watched Film")
    lst = make_list(owner, "Was public", movies=[movie])
    c = _as(viewer)
    _watch(c, lst, movie)
    _make_unlisted(lst)

    diary = c.get(reverse("lists:diary")).content.decode()
    page = c.get(movie.get_absolute_url()).content.decode()
    for html in (diary, page):
        assert f"/u/{lst.share_token}/" not in html
        assert "Was public" not in html


def test_diary_and_movie_page_link_unlisted_list_only_with_current_link(
    owner, viewer, make_list, make_movie
):  # type: ignore[no-untyped-def]
    movie = make_movie(4243, "Shared Film")
    lst = make_list(owner, "Link holders", visibility=V.UNLISTED, movies=[movie])
    c = _as(viewer)
    _watch(c, lst, movie, token=lst.share_token)
    old = lst.share_token
    assert f"/u/{old}/" in c.get(reverse("lists:diary")).content.decode()
    assert f"/u/{old}/" in c.get(movie.get_absolute_url()).content.decode()

    lst.regenerate_token()
    diary = c.get(reverse("lists:diary")).content.decode()
    page = c.get(movie.get_absolute_url()).content.decode()
    for html in (diary, page):
        assert f"/u/{lst.share_token}/" not in html
        assert "Link holders" not in html


@contextlib.contextmanager
def _lose_the_race(model):  # type: ignore[no-untyped-def]
    """Run the first INSERT into ``model``'s table twice, as if a concurrent request (a
    double click) inserted the same row just before ours."""
    table = model._meta.db_table
    raced = False

    def wrapper(execute, sql, params, many, context):  # type: ignore[no-untyped-def]
        nonlocal raced
        if not raced and sql.startswith(f'INSERT INTO "{table}"'):
            raced = True
            execute(sql, params, many, context)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        yield
    assert raced


def test_watch_toggle_double_click_does_not_error(owner, viewer, make_list, make_movie):  # type: ignore[no-untyped-def]
    from thelist.lists.models import WatchedItem

    movie = make_movie(4244, "Race Film")
    lst = make_list(owner, "Racy", movies=[movie])
    c = _as(viewer)
    c.post(reverse("lists:watch_create", kwargs={"short_id": lst.short_id}), {"name": "Run"})
    session = WatchSession.objects.get(list=lst)
    with _lose_the_race(WatchedItem):
        r = c.post(
            reverse("lists:watch_toggle", kwargs={"session_id": session.pk}),
            {"movie_id": movie.pk},
        )
    assert r.status_code == 302
    assert WatchedItem.objects.filter(session=session, movie=movie).count() == 1


def test_bookmark_double_click_does_not_error(owner, viewer, make_list):  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Racy bookmark")
    c = _as(viewer)
    with _lose_the_race(ListBookmark):
        r = c.post(reverse("lists:bookmark", kwargs={"slug": lst.slug, "short_id": lst.short_id}))
    assert r.status_code == 302
    assert ListBookmark.objects.filter(user=viewer, list=lst).count() == 1
