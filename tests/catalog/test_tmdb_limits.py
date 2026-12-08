"""TMDB API responses are read with a byte cap (security review, info item)."""

import pytest

from tests.catalog.conftest import movie_payload
from thelist.catalog import tmdb

pytestmark = pytest.mark.django_db


def test_oversized_tmdb_response_is_refused(tmdb_mock, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(tmdb, "MAX_API_BYTES", 2_000)
    payload = movie_payload()
    payload["overview"] = "x" * 5_000
    tmdb_mock.add("GET", "/3/movie/603", json=payload)
    with pytest.raises(tmdb.TmdbError):
        tmdb_mock.client().movie(603)
    assert len(tmdb_mock.requests) == 1  # not retried


def test_tmdb_response_under_the_cap_is_read(tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    assert tmdb.MAX_API_BYTES >= 1024 * 1024
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    assert tmdb_mock.client().movie(603)["id"] == 603
