from datetime import timedelta

import httpx
import pytest
from django.core.cache import cache
from django.utils import timezone

from tests.catalog.conftest import movie_payload
from thelist.catalog.importer import import_movie
from thelist.catalog.models import Movie, Poster, SyncCursor, TmdbCall
from thelist.catalog.tasks import check_changes, prune_tmdb_calls, refresh_movie, refresh_stale
from thelist.catalog.tmdb import TmdbUnavailable
from thelist.core.models import SiteSetting

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


def _jobs(app, name: str) -> list[dict]:
    return [j for j in app.connector.jobs.values() if j["task_name"] == name]


@pytest.fixture
def matrix(tmdb_mock) -> Movie:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    movie = import_movie(603)
    tmdb_mock.routes.clear()
    tmdb_mock.requests.clear()
    Movie.objects.filter(pk=movie.pk).update(last_synced_at=timezone.now() - timedelta(days=30))
    Poster.objects.filter(file_path="/p1.jpg").update(status=Poster.Status.READY)
    movie.refresh_from_db()
    return movie


def test_refresh_updates_fields_and_synced_at(matrix, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload(title="The Matrix (4K)", runtime=137))
    refresh_movie(movie_id=matrix.pk)
    matrix.refresh_from_db()
    assert (matrix.title, matrix.runtime) == ("The Matrix (4K)", 137)
    assert matrix.last_synced_at > timezone.now() - timedelta(minutes=1)


def test_refresh_404_flags_missing_keeps_row(matrix, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=404, json={})
    refresh_movie(movie_id=matrix.pk)
    matrix.refresh_from_db()
    assert matrix.tmdb_missing is True
    assert matrix.posters.count() == 2


def test_refresh_clears_missing_flag_when_back(matrix, tmdb_mock) -> None:
    Movie.objects.filter(pk=matrix.pk).update(tmdb_missing=True)
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    refresh_movie(movie_id=matrix.pk)
    matrix.refresh_from_db()
    assert matrix.tmdb_missing is False


def test_refresh_adult_flip_hides(matrix, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload(adult=True))
    refresh_movie(movie_id=matrix.pk)
    assert not Movie.objects.visible().filter(pk=matrix.pk).exists()


def test_refresh_new_default_poster_enqueues_download(
    matrix, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload(poster_path="/p2.jpg"))
    with django_capture_on_commit_callbacks(execute=True):
        refresh_movie(movie_id=matrix.pk)
    matrix.refresh_from_db()
    assert matrix.default_poster.file_path == "/p2.jpg"
    assert [j["args"] for j in _jobs(procrastinate_app, "catalog.download_poster")] == [
        {"poster_id": matrix.default_poster.pk}
    ]


def test_refresh_unchanged_ready_poster_enqueues_nothing(
    matrix, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    with django_capture_on_commit_callbacks(execute=True):
        refresh_movie(movie_id=matrix.pk)
    assert _jobs(procrastinate_app, "catalog.download_poster") == []


def test_refresh_keeps_removed_posters(matrix, tmdb_mock) -> None:
    data = movie_payload()
    data["images"]["posters"] = []
    tmdb_mock.add("GET", "/3/movie/603", json=data)
    refresh_movie(movie_id=matrix.pk)
    assert matrix.posters.filter(tmdb_removed=True).count() == 1  # /p2.jpg; /p1 still default
    assert matrix.posters.count() == 2


def test_refresh_tmdb_down_raises_for_retry(matrix, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=503, json={})
    with pytest.raises(TmdbUnavailable):
        refresh_movie(movie_id=matrix.pk)


def _changes(*ids: int):  # type: ignore[no-untyped-def]
    return {"page": 1, "total_pages": 1, "results": [{"id": i, "adult": False} for i in ids]}


def test_check_changes_refreshes_only_cached_ids(
    matrix, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    SiteSetting.objects.create(key="catalog.changes_feed_min_movies", value=0)
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes(603, 999))
    with django_capture_on_commit_callbacks(execute=True):
        check_changes(timestamp=0)
    assert [j["args"] for j in _jobs(procrastinate_app, "catalog.refresh_movie")] == [
        {"movie_id": matrix.pk}
    ]
    matrix.refresh_from_db()
    assert matrix.tmdb_changed_at is not None


def test_check_changes_clamps_window_to_14_days(tmdb_mock) -> None:
    SiteSetting.objects.create(key="catalog.changes_feed_min_movies", value=0)
    SyncCursor.objects.create(name="tmdb_changes", value=timezone.now() - timedelta(days=30))
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes())
    check_changes(timestamp=0)
    params = tmdb_mock.requests[0].url.params
    today = timezone.now().date()
    assert params["start_date"] == (today - timedelta(days=14)).isoformat()
    assert params["end_date"] == today.isoformat()


def test_check_changes_first_run_uses_one_day(tmdb_mock) -> None:
    SiteSetting.objects.create(key="catalog.changes_feed_min_movies", value=0)
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes())
    check_changes(timestamp=0)
    today = timezone.now().date()
    assert tmdb_mock.requests[0].url.params["start_date"] == (today - timedelta(days=1)).isoformat()


def test_check_changes_advances_cursor(tmdb_mock) -> None:
    SiteSetting.objects.create(key="catalog.changes_feed_min_movies", value=0)
    old = timezone.now() - timedelta(days=3)
    SyncCursor.objects.create(name="tmdb_changes", value=old)
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes())
    check_changes(timestamp=0)
    assert SyncCursor.objects.get(name="tmdb_changes").value > old


def test_check_changes_tmdb_down_keeps_cursor(tmdb_mock) -> None:
    SiteSetting.objects.create(key="catalog.changes_feed_min_movies", value=0)
    old = timezone.now() - timedelta(days=3)
    SyncCursor.objects.create(name="tmdb_changes", value=old)
    tmdb_mock.add("GET", "/3/movie/changes", raises=httpx.ConnectError("down"))
    with pytest.raises(TmdbUnavailable):
        check_changes(timestamp=0)
    assert SyncCursor.objects.get(name="tmdb_changes").value == old


def test_check_changes_skipped_below_min_movies_threshold(matrix, tmdb_mock) -> None:
    """Small/medium catalogs skip /3/movie/changes and rely on refresh_stale alone."""
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes(603))
    check_changes(timestamp=0)
    assert tmdb_mock.requests == []


def test_check_changes_skips_movies_synced_within_24h(
    matrix, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    SiteSetting.objects.create(key="catalog.changes_feed_min_movies", value=0)
    Movie.objects.filter(pk=matrix.pk).update(last_synced_at=timezone.now() - timedelta(hours=2))
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes(603))
    with django_capture_on_commit_callbacks(execute=True):
        check_changes(timestamp=0)
    assert _jobs(procrastinate_app, "catalog.refresh_movie") == []


def test_changed_movie_ids_caps_pages_at_max_pages(tmdb_mock) -> None:
    """TMDB rejects /3/movie/changes past page 1000 with HTTP 400; never loop past max_pages."""

    def paged(request: httpx.Request) -> httpx.Response:
        p = int(request.url.params["page"])
        if p > 3:
            return httpx.Response(400, json={"status_message": "page must be <= 1000"})
        return httpx.Response(200, json={"page": p, "total_pages": 1500, "results": [{"id": p}]})

    tmdb_mock.add("GET", "/3/movie/changes", callback=paged)
    today = timezone.now().date()
    ids = tmdb_mock.client().changed_movie_ids(today - timedelta(days=1), today, max_pages=3)
    assert ids == {1, 2, 3}
    assert len(tmdb_mock.requests) == 3


def test_background_sync_disabled_skips_scheduled_tmdb_tasks(
    settings, matrix, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    settings.CATALOG_BACKGROUND_SYNC = False
    SiteSetting.objects.create(key="catalog.changes_feed_min_movies", value=0)
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes(603))
    with django_capture_on_commit_callbacks(execute=True):
        check_changes(timestamp=0)
        refresh_stale(timestamp=0)
    assert tmdb_mock.requests == []
    assert _jobs(procrastinate_app, "catalog.refresh_movie") == []


def test_tmdb_call_records_caller_source(matrix, tmdb_mock) -> None:
    TmdbCall.objects.all().delete()
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    refresh_movie(movie_id=matrix.pk)
    call = TmdbCall.objects.get(endpoint="/3/movie/{id}")
    assert call.source == "refresh_movie"


def _stale(n: int) -> None:
    old = timezone.now() - timedelta(days=30)
    Movie.objects.bulk_create(
        [
            Movie(tmdb_id=10_000 + i, title=f"M{i}", slug=f"m{i}", last_synced_at=old)
            for i in range(n)
        ]
    )


def test_refresh_stale_spreads_batch(procrastinate_app, django_capture_on_commit_callbacks) -> None:
    # Steady state: 240 movies, 1 overdue -> the steady batch, ceil(240 / (7 * 24)) = 2.
    _stale(1)
    fresh = timezone.now()
    Movie.objects.bulk_create(
        [
            Movie(
                tmdb_id=20_000 + i,
                title=f"F{i}",
                slug=f"f{i}",
                last_synced_at=fresh,
                watch_providers={},
            )
            for i in range(239)
        ]
    )
    with django_capture_on_commit_callbacks(execute=True):
        refresh_stale(timestamp=0)
    assert len(_jobs(procrastinate_app, "catalog.refresh_movie")) == 1  # only 1 is overdue


def test_refresh_stale_catches_up_backlog(
    procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    _stale(240)  # all overdue, e.g. after a worker outage
    with django_capture_on_commit_callbacks(execute=True):
        refresh_stale(timestamp=0)
    assert len(_jobs(procrastinate_app, "catalog.refresh_movie")) == 10  # ceil(240 / 24)


def test_refresh_batch_capped(
    procrastinate_app, django_capture_on_commit_callbacks, monkeypatch
) -> None:
    from thelist.catalog import tasks

    monkeypatch.setattr(tasks, "MAX_REFRESH_BATCH", 5)
    _stale(240)
    with django_capture_on_commit_callbacks(execute=True):
        refresh_stale(timestamp=0)
    assert len(_jobs(procrastinate_app, "catalog.refresh_movie")) == 5


def test_refresh_stale_follows_interval_setting(
    procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    SiteSetting.objects.create(key="catalog.refresh_interval_days", value=1)
    _stale(240)
    with django_capture_on_commit_callbacks(execute=True):
        refresh_stale(timestamp=0)
    assert len(_jobs(procrastinate_app, "catalog.refresh_movie")) == 10


def test_refresh_stale_skips_fresh(procrastinate_app, django_capture_on_commit_callbacks) -> None:
    Movie.objects.create(
        tmdb_id=1, title="Fresh", last_synced_at=timezone.now(), watch_providers={}
    )
    with django_capture_on_commit_callbacks(execute=True):
        refresh_stale(timestamp=0)
    assert _jobs(procrastinate_app, "catalog.refresh_movie") == []


def test_refresh_not_queued_twice(
    matrix, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    tmdb_mock.add("GET", "/3/movie/changes", json=_changes(603))
    with django_capture_on_commit_callbacks(execute=True):
        check_changes(timestamp=0)
        refresh_stale(timestamp=0)
    assert len(_jobs(procrastinate_app, "catalog.refresh_movie")) == 1


def test_prune_tmdb_calls() -> None:
    TmdbCall.objects.create(endpoint="x", status=200, latency_ms=1)
    old = TmdbCall.objects.create(endpoint="x", status=200, latency_ms=1)
    TmdbCall.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=31))
    prune_tmdb_calls(timestamp=0)
    assert TmdbCall.objects.count() == 1


def test_refresh_adult_flip_downloads_no_poster(
    matrix, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload(adult=True, poster_path="/p2.jpg"))
    with django_capture_on_commit_callbacks(execute=True):
        refresh_movie(movie_id=matrix.pk)
    assert _jobs(procrastinate_app, "catalog.download_poster") == []


def test_download_task_skips_adult_movie(matrix, tmdb_mock) -> None:
    from thelist.catalog.tasks import download_poster

    Movie.objects.filter(pk=matrix.pk).update(is_adult=True)
    poster = matrix.posters.get(file_path="/p2.jpg")
    download_poster(poster_id=poster.pk)
    assert tmdb_mock.requests == []
