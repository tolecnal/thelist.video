import pytest
from django.core.cache import cache

from tests.catalog.conftest import movie_payload
from thelist.catalog.models import Movie
from thelist.catalog.search import normalise_query, search_movies

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear() -> None:
    cache.clear()


def _results(*rows):  # type: ignore[no-untyped-def]
    return {"page": 1, "total_pages": 1, "results": list(rows)}


MATRIX = {
    "id": 603,
    "title": "The Matrix",
    "release_date": "1999-03-30",
    "adult": False,
    "poster_path": "/p1.jpg",
}


def test_normalise_query() -> None:
    assert normalise_query("  Alien ") == "alien"
    assert normalise_query("\uff21\uff4c\uff49\uff45\uff4e")  # fullwidth "Alien" == "alien"
    assert normalise_query("the   big\tsleep") == "the big sleep"
    assert len(normalise_query("x" * 300)) == 100


def test_search_maps_results(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/search/movie", json=_results(MATRIX))
    [r] = search_movies("matrix")
    assert (r.tmdb_id, r.title, r.year, r.movie) == (603, "The Matrix", 1999, None)


def test_search_cached_between_variants(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/search/movie", json=_results(MATRIX))
    search_movies("Alien")
    search_movies(" alien ")
    assert len(tmdb_mock.requests) == 1
    assert tmdb_mock.requests[0].url.params["query"] == "alien"


def test_short_query_makes_no_request(tmdb_mock) -> None:
    assert search_movies("a") == []
    assert search_movies("   ") == []
    assert tmdb_mock.requests == []


def test_non_latin_query_works(tmdb_mock) -> None:
    tmdb_mock.add(
        "GET",
        "/3/search/movie",
        json=_results({"id": 129, "title": "千と千尋の神隠し", "release_date": "2001-07-20"}),
    )
    [r] = search_movies("千と千尋")
    assert r.title == "千と千尋の神隠し"
    assert tmdb_mock.requests[0].url.params["query"] == "千と千尋"


def test_adult_results_dropped(tmdb_mock) -> None:
    tmdb_mock.add(
        "GET", "/3/search/movie", json=_results(MATRIX, {**MATRIX, "id": 9, "adult": True})
    )
    assert [r.tmdb_id for r in search_movies("matrix")] == [603]


def test_cached_movie_attached_and_adult_cached_dropped(tmdb_mock) -> None:
    Movie.objects.create(tmdb_id=603, title="The Matrix")
    Movie.objects.create(tmdb_id=9, title="X", is_adult=True)
    tmdb_mock.add("GET", "/3/search/movie", json=_results(MATRIX, {**MATRIX, "id": 9}))
    results = search_movies("matrix")
    assert [r.tmdb_id for r in results] == [603]
    assert results[0].movie is not None


def test_search_requires_login(client) -> None:
    r = client.get("/movies/search/?q=matrix")
    assert r.status_code == 302
    assert "/accounts/login/" in r.url


def test_search_page_renders_results(client, user, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/search/movie", json=_results(MATRIX))
    client.force_login(user)
    html = client.get("/movies/search/?q=matrix").content.decode()
    assert "<html" in html and "The Matrix" in html and "1999" in html


def test_search_htmx_returns_partial(client, user, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/search/movie", json=_results(MATRIX))
    client.force_login(user)
    r = client.get("/movies/search/?q=matrix", headers={"HX-Request": "true"})
    html = r.content.decode()
    assert "<html" not in html and "The Matrix" in html


def test_results_show_local_poster_or_placeholder_never_tmdb_url(client, user, tmdb_mock) -> None:
    Movie.objects.create(tmdb_id=603, title="The Matrix")
    tmdb_mock.add(
        "GET", "/3/search/movie", json=_results(MATRIX, {**MATRIX, "id": 604, "title": "Reloaded"})
    )
    client.force_login(user)
    html = client.get("/movies/search/?q=matrix").content.decode()
    assert "image.tmdb.org" not in html
    assert "/movies/603-the-matrix/" in html
    assert 'name="tmdb_id" value="604"' in html


def test_search_tmdb_busy_shows_friendly_message(client, user, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/search/movie", status=429, json={}, headers={"Retry-After": "30"})
    client.force_login(user)
    r = client.get("/movies/search/?q=matrix", headers={"HX-Request": "true"})
    assert r.status_code == 503
    assert "try again" in r.content.decode().lower()


def test_search_is_rate_limited(client, user, tmdb_mock) -> None:
    from thelist.core.models import SiteSetting

    SiteSetting.objects.create(key="ratelimit.search", value="1/m")
    tmdb_mock.add("GET", "/3/search/movie", json=_results(MATRIX))
    client.force_login(user)
    assert client.get("/movies/search/?q=matrix").status_code == 200
    assert client.get("/movies/search/?q=matrix").status_code == 429


def test_import_view_redirects_to_movie_page(client, user, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    client.force_login(user)
    r = client.post("/movies/import/", {"tmdb_id": "603"})
    assert r.status_code == 302
    assert r.url == "/movies/603-the-matrix/"
    assert client.get(r.url).status_code == 200


def test_import_view_tmdb_down_friendly(client, user, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=503, json={})
    client.force_login(user)
    r = client.post("/movies/import/", {"tmdb_id": "603"})
    assert r.status_code == 503
    assert "try again" in r.content.decode().lower()
    assert not Movie.objects.exists()


def test_import_view_rejects_adult_and_bad_input(client, user, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/9", json=movie_payload(9, adult=True))
    client.force_login(user)
    assert client.post("/movies/import/", {"tmdb_id": "9"}).status_code == 404
    assert client.post("/movies/import/", {"tmdb_id": "abc"}).status_code == 400
    assert client.get("/movies/import/").status_code == 405


@pytest.mark.django_db
def test_import_unknown_tmdb_id_is_404(client, user, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/999999", status=404, json={})
    client.force_login(user)
    assert client.post("/movies/import/", {"tmdb_id": 999999}).status_code == 404


@pytest.mark.django_db
def test_busy_503_not_logged_as_error(client, user, tmdb_mock, caplog) -> None:
    import logging

    tmdb_mock.add("GET", "/3/search/movie", status=500, json={})
    client.force_login(user)
    with caplog.at_level(logging.WARNING):
        r = client.get("/movies/search/?q=matrix")
    assert r.status_code == 503
    errors = [rec for rec in caplog.records if rec.levelno >= logging.ERROR]
    assert errors == []
    assert [r.name for r in caplog.records if r.name == "thelist.unavailable"] == [
        "thelist.unavailable"
    ]


@pytest.mark.django_db
def test_error_results_not_pushed_to_history(client, user, tmdb_mock, settings) -> None:
    from thelist.core.models import SiteSetting

    tmdb_mock.add("GET", "/3/search/movie", status=500, json={})
    client.force_login(user)
    hx = {"HX-Request": "true"}
    busy = client.get("/movies/search/?q=matrix", headers=hx)
    assert busy.status_code == 503 and busy["HX-Push-Url"] == "false"
    SiteSetting.objects.update_or_create(key="ratelimit.search", defaults={"value": "1/m"})
    from django.core.cache import cache

    cache.clear()
    client.get("/movies/search/?q=a", headers=hx)
    limited = client.get("/movies/search/?q=b", headers=hx)
    assert limited.status_code == 429 and limited["HX-Push-Url"] == "false"
