from datetime import date

import pytest

from thelist.catalog.models import Movie, Poster

pytestmark = pytest.mark.django_db


@pytest.fixture
def matrix() -> Movie:
    m = Movie.objects.create(
        tmdb_id=603,
        title="The Matrix",
        release_date=date(1999, 3, 30),
        runtime=136,
        genres=["Action", "Science Fiction"],
        overview="A hacker learns the truth.",
        tagline="Welcome to the Real World.",
        imdb_id="tt0133093",
    )
    p = Poster.objects.create(movie=m, file_path="/p1.jpg", width=1000, height=1500)
    m.default_poster = p
    m.save()
    return m


def test_movie_page_renders_from_db_without_tmdb_call(client, matrix, tmdb_mock) -> None:
    r = client.get("/movies/603-the-matrix/")
    assert r.status_code == 200
    html = r.content.decode()
    for text in (
        "The Matrix",
        "1999",
        "2h 16m",
        "Action",
        "Science Fiction",
        "A hacker learns the truth.",
        "Welcome to the Real World.",
    ):
        assert text in html
    assert "https://www.imdb.com/title/tt0133093/" in html
    assert "https://www.themoviedb.org/movie/603" in html
    assert tmdb_mock.requests == []


def test_movie_page_is_public(client, matrix) -> None:
    assert client.get(matrix.get_absolute_url()).status_code == 200


def test_movie_page_404_for_adult(client) -> None:
    Movie.objects.create(tmdb_id=9, title="X", is_adult=True)
    assert client.get("/movies/9-x/").status_code == 404


def test_movie_page_404_for_uncached(client, tmdb_mock) -> None:
    assert client.get("/movies/604-reloaded/").status_code == 404
    assert tmdb_mock.requests == []


def test_wrong_slug_redirects(client, matrix) -> None:
    r = client.get("/movies/603-wrong/")
    assert r.status_code == 301
    assert r.url == "/movies/603-the-matrix/"


def test_movie_page_no_tmdb_image_urls(client, matrix) -> None:
    Poster.objects.filter(pk=matrix.default_poster_id).update(
        status=Poster.Status.READY,
        files={f: {"342": f"posters/603/abc-342.{f}"} for f in ("avif", "webp", "jpg")},
    )
    html = client.get("/movies/603-the-matrix/").content.decode()
    assert "image.tmdb.org" not in html
    assert "/media/posters/603/abc-342.avif" in html


def test_movie_page_has_og_basics(client, matrix) -> None:
    html = client.get("/movies/603-the-matrix/").content.decode()
    assert '<meta name="description" content="A hacker learns the truth.">' in html


def test_nav_has_search_for_signed_in(client, user) -> None:
    assert 'href="/movies/search/"' not in client.get("/about/").content.decode()
    client.force_login(user)
    assert 'href="/movies/search/"' in client.get("/about/").content.decode()
