"""List and movie factories for the lists tests."""

from typing import Any

import pytest

from tests.catalog.conftest import TmdbMock, tmdb_mock
from thelist.catalog.models import Movie, Poster
from thelist.lists.models import ListItem, MovieList


@pytest.fixture
def make_movie(db):  # type: ignore[no-untyped-def]
    def _make(tmdb_id: int, title: str = "", *, poster_ready: bool = False, **kw: Any) -> Movie:
        movie = Movie.objects.create(tmdb_id=tmdb_id, title=title or f"Movie {tmdb_id}", **kw)
        poster = Poster.objects.create(
            movie=movie, file_path=f"/{tmdb_id}.jpg", width=1000, height=1500
        )
        if poster_ready:
            poster.status = Poster.Status.READY
            poster.files = {
                f: {w: f"posters/{tmdb_id}/hash-{w}.{f}" for w in ("185", "342", "500")}
                for f in ("avif", "webp", "jpg")
            }
            poster.save()
        movie.default_poster = poster
        movie.save()
        return movie

    return _make


@pytest.fixture
def make_list(db):  # type: ignore[no-untyped-def]
    def _make(
        owner: Any,
        title: str = "My list",
        *,
        visibility: str = MovieList.Visibility.PUBLIC,
        movies: list[Movie] = (),  # type: ignore[assignment]
        **kw: Any,
    ) -> MovieList:
        lst = MovieList.objects.create(owner=owner, title=title, visibility=visibility, **kw)
        for i, movie in enumerate(movies):
            ListItem.objects.create(list=lst, movie=movie, position=i)
        return lst

    return _make


__all__ = ["TmdbMock", "tmdb_mock"]


@pytest.fixture(autouse=True)
def _fresh_cache(db) -> None:  # type: ignore[no-untyped-def]
    """Rate-limit counters and settings live in Valkey; start each test clean."""
    from django.core.cache import cache

    cache.clear()
