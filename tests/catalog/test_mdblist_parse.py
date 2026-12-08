"""Turning MDBList responses into MovieScores rows."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from thelist.catalog import mdblist_sync
from thelist.catalog.models import MovieScores

FIXTURE = Path(__file__).parent / "fixtures" / "mdblist_matrix.json"


def matrix() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text())
    return data


@pytest.mark.django_db
def test_apply_matrix_fixture(make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix", imdb_id="tt0133093")
    s = mdblist_sync.apply(movie, matrix(), with_parental=True)
    s.refresh_from_db()
    assert (s.rt_critic, s.rt_critic_votes, s.rt_certified_fresh) == (83, 209, True)
    assert (s.rt_audience, s.rt_audience_votes) == (85, 250000)
    assert (s.imdb_rating, s.imdb_votes) == (Decimal("8.7"), 2298660)
    assert (s.metacritic, s.metacritic_votes) == (73, 36)
    assert (s.letterboxd_rating, s.letterboxd_votes) == (Decimal("4.20"), 3249073)
    assert (s.parental_age, s.certification) == (15, "M")
    assert len(s.parental) == 4
    assert all(set(c) == {"key", "label", "level", "score", "summary"} for c in s.parental)
    violence = next(c for c in s.parental if c["key"] == "violence")
    assert violence["level"] == "Severe"
    assert s.fetched_at is not None and s.parental_fetched_at is not None
    assert s.source_url("tomatoes") == "https://www.rottentomatoes.com/m/matrix"
    assert s.source_url("popcorn") == "https://www.rottentomatoes.com/m/matrix"
    assert s.source_url("metacritic") == "https://www.metacritic.com/movie/the-matrix"
    assert s.source_url("letterboxd") == "https://letterboxd.com/film/the-matrix/"
    assert s.source_url("imdb") == "https://www.imdb.com/title/tt0133093/"
    assert s.source_url("trakt") == ""
    assert s.has_any_score


@pytest.mark.django_db
def test_apply_without_parental_keeps_existing_guide(make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603)
    first = mdblist_sync.apply(movie, matrix(), with_parental=True)
    guide, guide_at = first.parental, first.parental_fetched_at
    batch = {k: v for k, v in matrix().items() if k not in ("parental", "age_rating")}
    batch["ratings"] = [{"source": "tomatoes", "value": 90, "score": 90, "votes": 300}]
    s = mdblist_sync.apply(movie, batch, with_parental=False)
    s.refresh_from_db()
    assert s.rt_critic == 90
    assert (s.parental, s.parental_age, s.parental_fetched_at) == (guide, 15, guide_at)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "ratings",
    [
        [],
        [{"source": "tomatoes", "value": None, "score": None, "votes": None, "url": None}],
        [{"source": "somethingnew", "value": 5, "score": 50}],
        [{"source": "imdb"}],
        ["not a dict"],
        None,
    ],
)
def test_apply_handles_nulls_and_missing(make_movie, ratings) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603)
    s = mdblist_sync.apply(
        movie, {"ratings": ratings, "parental": None, "age_rating": None}, with_parental=True
    )
    s.refresh_from_db()
    assert s.rt_critic is None and s.imdb_rating is None and s.letterboxd_rating is None
    assert s.parental == [] and s.parental_age is None
    assert not s.has_any_score


@pytest.mark.django_db
def test_apply_rejects_out_of_range_scores(make_movie) -> None:  # type: ignore[no-untyped-def]
    ratings = [
        {"source": "tomatoes", "score": 140, "votes": -3},
        {"source": "imdb", "value": 11.5},
        {"source": "letterboxd", "value": "4.2"},
        {"source": "metacritic", "score": True},
    ]
    s = mdblist_sync.apply(make_movie(603), {"ratings": ratings}, with_parental=False)
    s.refresh_from_db()
    assert (s.rt_critic, s.rt_critic_votes, s.imdb_rating, s.metacritic) == (None,) * 4
    assert s.letterboxd_rating == Decimal("4.20")


@pytest.mark.django_db
def test_apply_none_marks_unknown(make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603)
    mdblist_sync.apply(movie, matrix(), with_parental=True)
    s = mdblist_sync.apply(movie, None, with_parental=True)
    s.refresh_from_db()
    assert s.fetched_at is not None and s.parental_fetched_at is not None
    assert s.rt_critic is None and s.parental == [] and s.links == {}
    assert MovieScores.objects.filter(movie=movie).count() == 1


@pytest.mark.django_db
def test_parental_summary_length_capped(make_movie) -> None:  # type: ignore[no-untyped-def]
    data = matrix()
    data["parental"]["categories"][0]["summary"] = "x" * 5000
    s = mdblist_sync.apply(make_movie(603), data, with_parental=True)
    s.refresh_from_db()
    assert len(s.parental[0]["summary"]) == 1000


@pytest.mark.django_db
def test_unsafe_link_paths_dropped(make_movie) -> None:  # type: ignore[no-untyped-def]
    ratings = [
        {"source": "tomatoes", "score": 80, "url": "//evil.example/x"},
        {"source": "letterboxd", "value": 4, "url": "javascript:alert(1)"},
        {"source": "imdb", "value": 8.0, "url": "/title/tt0133093\n"},
        {"source": "metacritic", "score": 73, "url": "/"},
    ]
    s = mdblist_sync.apply(make_movie(603), {"ratings": ratings}, with_parental=False)
    assert s.source_url("tomatoes") == ""
    assert s.source_url("letterboxd") == ""
    assert s.source_url("imdb") == ""
    assert s.source_url("metacritic") == ""


@pytest.mark.django_db
def test_parse_parental_deduplicates_categories(make_movie) -> None:  # type: ignore[no-untyped-def]
    data = {
        "parental": {
            "categories": [
                {"key": "violence", "level": "Mild"},
                {"key": "violence", "level": "Severe"},
                {"key": "nudity", "level": "None"},
            ]
        }
    }
    s = mdblist_sync.apply(make_movie(604), data, with_parental=True)
    assert [c["key"] for c in s.parental] == ["violence", "nudity"]
