from html import unescape

import httpx
import pytest
from django.test import Client

from tests.catalog.conftest import movie_payload
from thelist.catalog.models import Movie
from thelist.core.models import SiteSetting
from thelist.lists.models import ListItem, MovieList

pytestmark = pytest.mark.django_db
HX = {"HX-Request": "true"}


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def lst(owner, make_list):  # type: ignore[no-untyped-def]
    return make_list(owner, "Editing", visibility=MovieList.Visibility.PUBLIC)


@pytest.fixture
def oc(owner) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(owner)
    return c


def _add(c: Client, lst: MovieList, tmdb_id: int):  # type: ignore[no-untyped-def]
    return c.post(f"/lists/{lst.short_id}/items/", {"tmdb_id": tmdb_id}, headers=HX)


def _titles(lst: MovieList) -> list[str]:
    return [i.movie.title for i in lst.items.select_related("movie")]


def test_add_appends_in_order(oc, lst, make_movie) -> None:
    make_movie(1, "First")
    make_movie(2, "Second")
    assert _add(oc, lst, 1).status_code == 200
    r = _add(oc, lst, 2)
    assert r.status_code == 200
    assert _titles(lst) == ["First", "Second"]
    assert list(lst.items.values_list("position", flat=True)) == [0, 1]
    html = r.content.decode()
    assert 'id="list-items"' in html and "First" in html and "Second" in html


def test_add_imports_uncached_movie(oc, lst, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload(603))
    r = _add(oc, lst, 603)
    assert r.status_code == 200
    assert _titles(lst) == ["The Matrix"]


def test_add_same_movie_twice_one_item_friendly_message(oc, lst, make_movie) -> None:
    make_movie(1, "Once")
    _add(oc, lst, 1)
    r = _add(oc, lst, 1)
    assert r.status_code == 200
    assert "Once is already in this list." in r.content.decode()
    assert lst.items.count() == 1


def test_concurrent_add_integrity_error_handled(oc, lst, tmdb_mock) -> None:
    def racing(request: httpx.Request) -> httpx.Response:
        # Another request imports the movie and adds it while we wait for TMDB.
        movie = Movie.objects.create(tmdb_id=603, title="The Matrix")
        ListItem.objects.create(list=lst, movie=movie, position=0)
        return httpx.Response(200, json=movie_payload(603))

    tmdb_mock.add("GET", "/3/movie/603", callback=racing)
    r = _add(oc, lst, 603)
    assert r.status_code == 200
    assert "already in this list" in r.content.decode()
    assert lst.items.count() == 1


def test_item_limit_boundary(oc, lst, make_movie) -> None:
    SiteSetting.objects.update_or_create(key="lists.max_items", defaults={"value": 3})
    for i in range(1, 5):
        make_movie(i)
    for i in (1, 2, 3):
        assert _add(oc, lst, i).status_code == 200
    r = _add(oc, lst, 4)
    assert "A list can hold at most 3 movies." in r.content.decode()
    assert lst.items.count() == 3


def test_item_limit_default_is_500(oc, lst, make_movie) -> None:
    movies = Movie.objects.bulk_create(
        Movie(tmdb_id=10_000 + i, title=f"M{i}", slug=f"m{i}") for i in range(500)
    )
    ListItem.objects.bulk_create(
        ListItem(list=lst, movie=m, position=i) for i, m in enumerate(movies[:499])
    )
    assert _add(oc, lst, 10_499).status_code == 200
    assert lst.items.count() == 500
    make_movie(1)
    assert "at most 500 movies" in _add(oc, lst, 1).content.decode()


def test_add_adult_refused(oc, lst, tmdb_mock, make_movie) -> None:
    tmdb_mock.add("GET", "/3/movie/7", json=movie_payload(7, adult=True))
    r = _add(oc, lst, 7)
    assert r.status_code == 200
    assert "This title can't be added." in unescape(r.content.decode())
    make_movie(8, is_adult=True)
    assert "This title can't be added." in unescape(_add(oc, lst, 8).content.decode())
    assert lst.items.count() == 0


def test_add_tmdb_down_friendly(oc, lst, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=500)
    r = _add(oc, lst, 603)
    assert r.status_code == 503
    assert "TMDB is busy" in r.content.decode()
    assert lst.items.count() == 0


def test_add_bad_id_400(oc, lst) -> None:
    assert _add(oc, lst, "abc").status_code == 400  # type: ignore[arg-type]


def test_remove_renumbers(oc, owner, make_list, make_movie) -> None:
    lst = make_list(owner, movies=[make_movie(i) for i in (1, 2, 3)])
    middle = lst.items.get(position=1)
    r = oc.post(f"/lists/{lst.short_id}/items/{middle.pk}/remove/", headers=HX)
    assert r.status_code == 200
    assert list(lst.items.values_list("position", flat=True)) == [0, 1]
    assert [i.movie.tmdb_id for i in lst.items.all()] == [1, 3]


def test_note_saved_and_length_capped(oc, owner, make_list, make_movie) -> None:
    lst = make_list(owner, movies=[make_movie(1)])
    item = lst.items.get()
    url = f"/lists/{lst.short_id}/items/{item.pk}/note/"
    r = oc.post(url, {"note": "  Watch at Christmas  "}, headers=HX)
    assert r.status_code == 200 and "Watch at Christmas" in r.content.decode()
    item.refresh_from_db()
    assert item.note == "Watch at Christmas"
    assert oc.post(url, {"note": "x" * 501}, headers=HX).status_code == 400
    item.refresh_from_db()
    assert item.note == "Watch at Christmas"


def test_item_endpoints_404_for_other_users(make_user, owner, make_list, make_movie) -> None:
    lst = make_list(owner, movies=[make_movie(1)])
    item = lst.items.get()
    make_movie(2)
    c = Client()
    c.force_login(make_user("other@example.com"))
    base = f"/lists/{lst.short_id}"
    assert c.get(f"{base}/search/?q=matrix", headers=HX).status_code == 404
    assert c.post(f"{base}/items/", {"tmdb_id": 2}, headers=HX).status_code == 404
    assert c.post(f"{base}/items/{item.pk}/remove/", headers=HX).status_code == 404
    assert c.post(f"{base}/items/{item.pk}/note/", {"note": "x"}, headers=HX).status_code == 404
    assert lst.items.count() == 1
    item.refresh_from_db()
    assert item.note == ""


def test_item_from_other_list_404(oc, owner, make_list, make_movie) -> None:
    a = make_list(owner, "A", movies=[make_movie(1)])
    b = make_list(owner, "B")
    item = a.items.get()
    assert oc.post(f"/lists/{b.short_id}/items/{item.pk}/remove/", headers=HX).status_code == 404
    assert a.items.count() == 1


def test_writes_rate_limited(oc, lst, make_movie) -> None:
    SiteSetting.objects.update_or_create(key="ratelimit.write", defaults={"value": "2/m"})
    for i in (1, 2, 3):
        make_movie(i)
    assert _add(oc, lst, 1).status_code == 200
    assert _add(oc, lst, 2).status_code == 200
    assert _add(oc, lst, 3).status_code == 429
    assert lst.items.count() == 2


def test_editor_search_marks_movies_already_in_list(oc, lst, make_movie, tmdb_mock) -> None:
    make_movie(603, "The Matrix")
    _add(oc, lst, 603)
    tmdb_mock.add(
        "GET",
        "/3/search/movie",
        json={
            "page": 1,
            "results": [
                {"id": 603, "title": "The Matrix", "release_date": "1999-03-30"},
                {"id": 604, "title": "The Matrix Reloaded", "release_date": "2003-05-15"},
            ],
        },
    )
    r = oc.get(f"/lists/{lst.short_id}/search/?q=matrix", headers=HX)
    assert r.status_code == 200
    html = r.content.decode()
    assert html.count('name="tmdb_id"') == 1 and 'value="604"' in html
    assert "In this list" in html


def test_edit_page_has_add_and_remove_controls(oc, owner, make_list, make_movie) -> None:
    lst = make_list(owner, movies=[make_movie(1)])
    html = oc.get(lst.get_absolute_url() + "edit/").content.decode()
    assert f"/lists/{lst.short_id}/search/" in html
    assert f"/lists/{lst.short_id}/items/{lst.items.get().pk}/remove/" in html
    public_html = Client().get(lst.get_absolute_url()).content.decode()
    assert "/remove/" not in public_html


def test_write_touches_updated_at(oc, lst, make_movie) -> None:
    before = lst.updated_at
    make_movie(1)
    _add(oc, lst, 1)
    lst.refresh_from_db()
    assert lst.updated_at > before


def test_add_unknown_tmdb_id_says_not_found(oc, lst, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/999999", status=404, json={})
    r = _add(oc, lst, 999999)
    assert r.status_code == 200
    html = unescape(r.content.decode())
    assert "couldn't find that movie on TMDB" in html
    assert "TMDB is busy" not in html


def test_note_save_does_not_move_focus_to_poster(oc, owner, make_list, make_movie) -> None:
    lst = make_list(owner, movies=[make_movie(1)])
    item = lst.items.get()
    r = oc.post(f"/lists/{lst.short_id}/items/{item.pk}/note/", {"note": "Hi"}, headers=HX)
    assert r.status_code == 200
    assert "data-focus-opener" not in r.content.decode()
