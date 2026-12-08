"""TMDB watch providers: fetched with the movie, trimmed per country, providers upserted."""

from typing import Any

import pytest
from django.utils import timezone

from thelist.catalog.importer import apply_details
from thelist.catalog.models import Movie, WatchProvider
from thelist.catalog.tasks import refresh_stale

from .conftest import movie_payload

pytestmark = pytest.mark.django_db


def _offer(pid: int, name: str, logo: str, prio: int) -> dict[str, Any]:
    return {"provider_id": pid, "provider_name": name, "logo_path": logo, "display_priority": prio}


def _payload(results: Any) -> dict[str, Any]:
    return movie_payload(**{"watch/providers": {"results": results}})


NO = {
    "link": "https://www.themoviedb.org/movie/603-the-matrix/watch?locale=NO",
    "flatrate": [_offer(8, "Netflix", "/n.png", 2), _offer(76, "Viaplay", "/v.png", 1)],
    "rent": [_offer(2, "Apple TV Store", "/a.png", 8)],
}


def _logo_jobs(app) -> list[dict]:  # type: ignore[no-untyped-def]
    return [
        j for j in app.connector.jobs.values() if j["task_name"] == "catalog.download_provider_logo"
    ]


def test_movie_request_appends_watch_providers(tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog import tmdb

    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    tmdb.get_client(interactive=False).movie(603)
    assert "watch/providers" in tmdb_mock.requests[0].url.params["append_to_response"].split(",")


def test_apply_details_stores_trimmed_providers() -> None:
    movie = Movie(tmdb_id=603)
    apply_details(movie, _payload({"NO": NO}))
    movie.refresh_from_db()
    assert movie.watch_providers["NO"]["flatrate"] == [76, 8]
    assert movie.watch_providers["NO"]["rent"] == [2]
    assert movie.watch_providers["NO"]["buy"] == []
    assert movie.watch_providers["NO"]["link"] == NO["link"]
    assert "watch/providers" not in movie.raw
    assert WatchProvider.objects.get(pk=8).name == "Netflix"
    assert WatchProvider.objects.count() == 3


def test_apply_details_without_provider_data_stores_empty() -> None:
    movie = Movie(tmdb_id=603)
    apply_details(movie, movie_payload())
    movie.refresh_from_db()
    assert movie.watch_providers == {}


def test_apply_details_queues_logo_once(
    procrastinate_app, django_capture_on_commit_callbacks
) -> None:  # type: ignore[no-untyped-def]
    movie = Movie(tmdb_id=603)
    with django_capture_on_commit_callbacks(execute=True):
        apply_details(movie, _payload({"NO": NO}))
    assert sorted(j["args"]["provider_id"] for j in _logo_jobs(procrastinate_app)) == [2, 8, 76]
    procrastinate_app.connector.jobs.clear()
    with django_capture_on_commit_callbacks(execute=True):
        apply_details(movie, _payload({"NO": NO}))
    assert _logo_jobs(procrastinate_app) == []
    WatchProvider.objects.filter(pk=8).update(
        status=WatchProvider.Status.READY, logo="providers/8-x.png"
    )
    changed = {**NO, "flatrate": [_offer(8, "Netflix", "/n2.png", 2)]}
    with django_capture_on_commit_callbacks(execute=True):
        apply_details(movie, _payload({"NO": changed}))
    assert [j["args"]["provider_id"] for j in _logo_jobs(procrastinate_app)] == [8]
    assert WatchProvider.objects.get(pk=8).status == WatchProvider.Status.PENDING


def test_apply_details_skips_malformed_providers(
    procrastinate_app, django_capture_on_commit_callbacks
) -> None:  # type: ignore[no-untyped-def]
    movie = Movie(tmdb_id=603)
    with django_capture_on_commit_callbacks(execute=True):
        apply_details(movie, _payload("not a dict"))
    movie.refresh_from_db()
    assert movie.watch_providers == {}
    weird = {
        "NO": {
            "link": 5,
            "flatrate": "Netflix",
            "rent": [
                {"provider_name": "No id"},
                _offer(9, "Bad logo", "../x", 1),
                _offer(10, "Twice", "/t.png", 2),
                _offer(10, "Twice", "/t.png", 2),
                "junk",
            ],
        },
        "toolong": {"flatrate": [_offer(11, "X", "/x.png", 1)]},
        "SE": "nope",
    }
    with django_capture_on_commit_callbacks(execute=True):
        apply_details(movie, _payload(weird))
    movie.refresh_from_db()
    assert movie.watch_providers == {
        "NO": {"link": "", "flatrate": [], "free": [], "ads": [], "rent": [9, 10], "buy": []}
    }
    assert WatchProvider.objects.get(pk=9).logo_path == ""
    assert [j["args"]["provider_id"] for j in _logo_jobs(procrastinate_app)] == [10]


def test_refresh_stale_treats_missing_providers_as_overdue(
    procrastinate_app, django_capture_on_commit_callbacks
) -> None:  # type: ignore[no-untyped-def]
    now = timezone.now()
    Movie.objects.create(tmdb_id=1, title="Old data", last_synced_at=now, watch_providers=None)
    Movie.objects.create(tmdb_id=2, title="Has data", last_synced_at=now, watch_providers={})
    with django_capture_on_commit_callbacks(execute=True):
        refresh_stale(timestamp=0)
    queued = {
        j["args"]["movie_id"]
        for j in procrastinate_app.connector.jobs.values()
        if j["task_name"] == "catalog.refresh_movie"
    }
    assert queued == {Movie.objects.get(tmdb_id=1).pk}


def test_regions_script_is_not_gitignored() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    assert (root / "bin" / "update_watch_regions.py").exists()
    assert "!bin/update_watch_regions.py" in (root / ".gitignore").read_text().splitlines()


def test_refresh_404_is_not_refetched_hourly(
    tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog.tasks import refresh_movie

    gone = Movie.objects.create(tmdb_id=603, title="Gone", last_synced_at=None)
    tmdb_mock.add("GET", "/3/movie/603", status=404, json={})
    refresh_movie(movie_id=gone.pk)
    gone.refresh_from_db()
    assert gone.tmdb_missing and gone.watch_providers == {}
    with django_capture_on_commit_callbacks(execute=True):
        refresh_stale(timestamp=0)
    assert not [
        j
        for j in procrastinate_app.connector.jobs.values()
        if j["task_name"] == "catalog.refresh_movie"
    ]


def test_provider_created_concurrently_does_not_fail(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Another import created the provider between our read and our insert."""
    WatchProvider.objects.create(provider_id=8, name="Netflix", logo_path="/n.png")
    real_in_bulk = WatchProvider.objects.in_bulk
    monkeypatch.setattr(
        type(WatchProvider.objects), "in_bulk", lambda self, ids=None: {}, raising=False
    )
    movie = Movie(tmdb_id=603)
    apply_details(movie, _payload({"NO": NO}))  # must not raise IntegrityError
    monkeypatch.setattr(type(WatchProvider.objects), "in_bulk", real_in_bulk, raising=False)
    assert WatchProvider.objects.filter(pk=8).count() == 1


@pytest.mark.parametrize(
    "offer",
    [
        _offer(2**31, "Huge id", "/h.png", 1),
        _offer(12, "Long logo", "/" + "a" * 120 + ".png", 1),
    ],
)
def test_out_of_range_provider_fields_do_not_fail(offer) -> None:  # type: ignore[no-untyped-def]
    movie = Movie(tmdb_id=603)
    apply_details(movie, _payload({"NO": {"flatrate": [offer]}}))
    movie.refresh_from_db()
    if offer["provider_id"] == 2**31:
        assert movie.watch_providers["NO"]["flatrate"] == []
    else:
        assert movie.watch_providers["NO"]["flatrate"] == [12]
        assert WatchProvider.objects.get(pk=12).logo_path == ""
