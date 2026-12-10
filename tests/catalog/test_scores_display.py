"""MDBList scores and parental guide on the movie page; the MDBList credit on About."""

import json
from pathlib import Path

import pytest
from django.urls import reverse

from thelist.catalog import mdblist, mdblist_sync

FIXTURE = Path(__file__).parent / "fixtures" / "mdblist_matrix.json"


@pytest.fixture
def scored(make_movie, settings):  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = "k-test"
    movie = make_movie(603, "The Matrix", imdb_id="tt0133093")
    mdblist_sync.apply(movie, json.loads(FIXTURE.read_text()), with_parental=True)
    return movie


def _page(client, movie) -> str:  # type: ignore[no-untyped-def]
    response = client.get(movie.get_absolute_url())
    assert response.status_code == 200
    return str(response.content.decode())


@pytest.mark.django_db
def test_movie_page_shows_scores_and_links(client, scored) -> None:  # type: ignore[no-untyped-def]
    html = _page(client, scored)
    for text in ("83%", "85%", "8.7", "73", "4.2", "Certified Fresh"):
        assert text in html
    assert 'href="https://www.rottentomatoes.com/m/matrix"' in html
    assert 'href="https://www.imdb.com/title/tt0133093/"' in html
    assert 'href="https://letterboxd.com/film/the-matrix/"' in html
    assert 'rel="noopener noreferrer"' in html
    assert "Ratings and parental guide via MDBList" in html
    assert "k-test" not in html


@pytest.mark.django_db
def test_movie_page_parental_guide(client, scored) -> None:  # type: ignore[no-untyped-def]
    html = _page(client, scored)
    assert "<details" in html and "Parental guide" in html and "15+" in html
    assert "Severe" in html
    assert "Frequent stylized martial arts" in html


@pytest.mark.django_db
def test_no_key_hides_everything(client, scored, settings) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = ""
    html = _page(client, scored)
    for text in ("83%", "Parental guide", "MDBList", "rottentomatoes.com"):
        assert text not in html


@pytest.mark.django_db
def test_missing_scores_not_rendered(client, make_movie, settings) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = "k-test"
    movie = make_movie(604, "Partial")
    ratings = [{"source": "tomatoes", "score": 61, "votes": 12, "url": "/m/partial"}]
    mdblist_sync.apply(movie, {"ratings": ratings}, with_parental=True)
    html = _page(client, movie)
    assert "61%" in html
    for text in ("Metacritic", "Letterboxd", "IMDb", "Parental guide", "Certified Fresh"):
        assert text not in html


@pytest.mark.django_db
def test_unscored_movie_shows_no_credit(client, make_movie, settings) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = "k-test"
    html = _page(client, make_movie(605, "Unscored"))
    assert "MDBList" not in html


@pytest.mark.django_db
def test_about_credits_mdblist_only_when_enabled(client, settings) -> None:  # type: ignore[no-untyped-def]
    import re

    settings.MDBLIST_API_KEY = ""
    assert "MDBList" not in client.get(reverse("about")).content.decode()
    settings.MDBLIST_API_KEY = "k-test"
    html = client.get(reverse("about")).content.decode()
    hrefs = set(re.findall(r'href="([^"]+)"', html))
    assert "MDBList" in html and any(href == "https://mdblist.com" for href in hrefs)


@pytest.mark.django_db
def test_no_mdblist_requests_on_page_view(client, scored, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def boom() -> None:
        raise AssertionError("no MDBList call on the request path")

    monkeypatch.setattr(mdblist, "get_client", boom)
    monkeypatch.setattr(mdblist, "take_budget", boom)
    assert "83%" in _page(client, scored)


@pytest.mark.django_db
def test_about_uses_the_single_enabled_check(client, settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import re

    settings.MDBLIST_API_KEY = ""
    monkeypatch.setattr(mdblist, "enabled", lambda: True)
    hrefs = set(re.findall(r'href="([^"]+)"', client.get(reverse("about")).content.decode()))
    assert any(href == "https://mdblist.com" for href in hrefs)
