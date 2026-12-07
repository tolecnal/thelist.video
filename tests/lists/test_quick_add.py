"""Add a movie to one or more of your lists from search results and the movie page."""

import pytest
from django.core.cache import cache
from django.test import Client

from tests.catalog.conftest import movie_payload
from thelist.core.models import SiteSetting
from thelist.lists import item_views
from thelist.lists.models import MovieList

pytestmark = pytest.mark.django_db
HX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _clear() -> None:
    cache.clear()


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def oc(owner) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(owner)
    return c


def _quick(c: Client, lst: MovieList, tmdb_id: int, **headers):  # type: ignore[no-untyped-def]
    return c.post(f"/lists/{lst.short_id}/items/quick-add/", {"tmdb_id": tmdb_id}, headers=headers)


def test_menu_lists_users_lists_with_state(oc, owner, make_list, make_movie, make_user) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    has = make_list(owner, "Has it", movies=[movie])
    make_list(owner, "Empty one")
    make_list(make_user("other@example.com"), "Not mine")
    html = oc.get("/movies/603/my-lists/", headers=HX).content.decode()
    assert "Has it" in html and "Empty one" in html
    assert "Not mine" not in html
    row = html.split("Has it")[1].split("</form>")[0]
    assert "In this list" in row
    assert f"/lists/{has.short_id}/items/quick-add/" in html


def test_quick_add_adds_and_returns_ticked_row(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    make_movie(603, "The Matrix")
    lst = make_list(owner, "Mine")
    r = _quick(oc, lst, 603, **HX)
    assert r.status_code == 200
    assert "In this list" in r.content.decode()
    assert lst.items.count() == 1


def test_quick_add_already_in_list_returns_ticked(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    lst = make_list(owner, "Mine", movies=[movie])
    r = _quick(oc, lst, 603, **HX)
    assert "In this list" in r.content.decode()
    assert lst.items.count() == 1


def test_quick_add_list_full_inline_error(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    SiteSetting.objects.update_or_create(key="lists.max_items", defaults={"value": "1"})
    lst = make_list(owner, "Mine", movies=[make_movie(1)])
    make_movie(603)
    html = _quick(oc, lst, 603, **HX).content.decode()
    assert 'role="alert"' in html
    assert "at most 1" in html
    assert lst.items.count() == 1


def test_quick_add_other_users_list_404(oc, make_user, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    make_movie(603)
    theirs = make_list(make_user("other@example.com"), "Theirs")
    assert _quick(oc, theirs, 603, **HX).status_code == 404
    assert theirs.items.count() == 0


def test_quick_add_adult_refused(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    make_movie(66, is_adult=True)
    lst = make_list(owner, "Mine")
    html = _quick(oc, lst, 66, **HX).content.decode()
    assert "can&#x27;t be added" in html
    assert lst.items.count() == 0


def test_quick_add_imports_unknown_movie(oc, owner, make_list, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload(603))
    lst = make_list(owner, "Mine")
    assert "In this list" in _quick(oc, lst, 603, **HX).content.decode()
    assert lst.items.get().movie.tmdb_id == 603


def test_quick_add_queues_og(oc, owner, make_list, make_movie, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    calls = []
    monkeypatch.setattr(item_views, "queue_og", calls.append)
    make_movie(603)
    lst = make_list(owner, "Mine")
    _quick(oc, lst, 603, **HX)
    assert [c.pk for c in calls] == [lst.pk]


def test_quick_add_without_htmx_redirects_to_movie(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    lst = make_list(owner, "Mine")
    r = _quick(oc, lst, 603)
    assert r.status_code == 302
    assert r["Location"] == movie.get_absolute_url()


def test_search_result_has_add_to_list_button_only_with_lists(
    oc, owner, make_list, tmdb_mock
) -> None:  # type: ignore[no-untyped-def]
    payload = {
        "page": 1,
        "total_pages": 1,
        "results": [
            {"id": 603, "title": "The Matrix", "release_date": "1999-03-30", "adult": False}
        ],
    }
    tmdb_mock.add("GET", "/3/search/movie", json=payload)
    assert "/movies/603/my-lists/" not in oc.get("/movies/search/?q=matrix").content.decode()
    make_list(owner, "Mine")
    assert "/movies/603/my-lists/" in oc.get("/movies/search/?q=matrix").content.decode()


def test_movie_page_has_add_menu_no_js_form(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    lst = make_list(owner, "Mine")
    html = oc.get(movie.get_absolute_url()).content.decode()
    assert f'action="/lists/{lst.short_id}/items/quick-add/"' in html
    assert 'method="post"' in html


def test_movie_page_without_login_has_no_menu(client, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    make_list(owner, "Mine")
    assert "quick-add" not in client.get(movie.get_absolute_url()).content.decode()


def test_quick_add_without_htmx_shows_error_on_movie_page(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    SiteSetting.objects.update_or_create(key="lists.max_items", defaults={"value": "1"})
    lst = make_list(owner, "Mine", movies=[make_movie(1)])
    make_movie(603, "The Matrix")
    r = oc.post(f"/lists/{lst.short_id}/items/quick-add/", {"tmdb_id": 603}, follow=True)
    assert "A list can hold at most 1 movies." in r.content.decode()


SEARCH = {
    "page": 1,
    "total_pages": 1,
    "results": [{"id": 603, "title": "The Matrix", "release_date": "1999-03-30", "adult": False}],
}


def _menu(html: str) -> str:
    return html.split("data-menu")[1].split("</details>")[0]


def test_unknown_hit_menu_without_js_offers_movie_page(oc, owner, make_list, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    make_list(owner, "Mine")
    tmdb_mock.add("GET", "/3/search/movie", json=SEARCH)
    menu = _menu(oc.get("/movies/search/?q=matrix").content.decode())
    assert 'action="/movies/import/"' in menu
    assert "Loading" not in menu


def test_search_menu_is_not_a_nested_live_region(oc, owner, make_list, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    make_list(owner, "Mine")
    tmdb_mock.add("GET", "/3/search/movie", json=SEARCH)
    assert "aria-live" not in _menu(oc.get("/movies/search/?q=matrix").content.decode())


def test_add_row_can_take_focus(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    make_movie(603)
    lst = make_list(owner, "Mine")
    html = _quick(oc, lst, 603, **HX).content.decode()
    assert 'tabindex="-1"' in html
    assert "data-add-row" in html


def test_summary_marker_hidden_in_safari() -> None:
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "assets/css/input.css").read_text()
    assert "::-webkit-details-marker" in css


def test_movie_page_reads_lists_once(oc, owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    movie = make_movie(603)
    make_list(owner, "Mine")
    with CaptureQueriesContext(connection) as ctx:
        oc.get(movie.get_absolute_url())
    mine = f'"lists_movielist"."owner_id" = {owner.pk}'
    owner_lists = [q for q in ctx.captured_queries if mine in q["sql"]]
    assert len(owner_lists) == 1, [q["sql"][:120] for q in owner_lists]
