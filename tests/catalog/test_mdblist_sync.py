"""The hourly MDBList sync: backfill, ratings refresh, parental refresh, import hook."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from thelist.catalog import mdblist, mdblist_sync, tasks
from thelist.catalog.importer import import_movie
from thelist.catalog.models import Movie, MovieScores
from thelist.core.models import SiteSetting

from .conftest import movie_payload


def _ratings(score: int) -> list[dict[str, Any]]:
    return [{"source": "tomatoes", "value": score, "score": score, "votes": 10}]


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.fail_on: dict[int, Exception] = {}
        self.unknown: set[int] = set()
        self.remaining: int | None = None

    def movie(self, tmdb_id: int) -> dict[str, Any] | None:
        self.calls.append(("movie", tmdb_id))
        if len(self.calls) in self.fail_on:
            raise self.fail_on[len(self.calls)]
        if tmdb_id in self.unknown:
            return None
        parental = {"age": 12, "categories": [{"key": "violence", "level": "Mild"}]}
        return {"ids": {"tmdb": tmdb_id}, "ratings": _ratings(70), "parental": parental}

    def movies(self, tmdb_ids: list[int]) -> list[dict[str, Any]]:
        self.calls.append(("movies", list(tmdb_ids)))
        return [{"ids": {"tmdb": i}, "ratings": _ratings(80)} for i in tmdb_ids]


@pytest.fixture(autouse=True)
def _fresh_budget(settings) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = "k-test"
    cache.clear()


def _movies(n: int, **kw: Any) -> list[Movie]:
    return Movie.objects.bulk_create(
        [Movie(tmdb_id=1000 + i, title=f"M{i}", slug=f"m{i}", **kw) for i in range(n)]
    )


def _scores(movies: list[Movie], *, fetched_days: int, parental_days: int) -> None:
    now = timezone.now()
    MovieScores.objects.bulk_create(
        [
            MovieScores(
                movie=m,
                fetched_at=now - timedelta(days=fetched_days),
                parental_fetched_at=now - timedelta(days=parental_days),
            )
            for m in movies
        ]
    )


@pytest.mark.django_db
def test_backfills_new_movies_with_parental() -> None:
    a, b = _movies(2)
    client = FakeClient()
    assert mdblist_sync.run(client) == {"new": 2, "refreshed": 0, "parental": 0}
    assert client.calls == [("movie", b.tmdb_id), ("movie", a.tmdb_id)]  # newest first
    s = MovieScores.objects.get(movie=a)
    assert (s.rt_critic, s.parental_age, s.parental[0]["level"]) == (70, 12, "Mild")


@pytest.mark.django_db
def test_refreshes_stale_ratings_in_batches_of_200() -> None:
    movies = _movies(450)
    _scores(movies, fetched_days=8, parental_days=1)
    client = FakeClient()
    assert mdblist_sync.run(client)["refreshed"] == 450
    assert [len(ids) for kind, ids in client.calls] == [200, 200, 50]
    assert {k for k, _ in client.calls} == {"movies"}
    assert set(MovieScores.objects.values_list("rt_critic", flat=True)) == {80}
    assert mdblist_sync.run(FakeClient()) == {"new": 0, "refreshed": 0, "parental": 0}


@pytest.mark.django_db
def test_batch_absent_movie_keeps_scores() -> None:
    movies = _movies(2)
    _scores(movies, fetched_days=8, parental_days=1)
    MovieScores.objects.update(rt_critic=50)
    client = FakeClient()
    client.movies = lambda ids: [{"ids": {"tmdb": ids[0]}, "ratings": _ratings(80)}]  # type: ignore[method-assign]
    mdblist_sync.run(client)
    assert MovieScores.objects.get(movie=movies[0]).rt_critic == 80
    kept = MovieScores.objects.get(movie=movies[1])
    assert kept.rt_critic == 50  # a missing batch entry keeps what we had
    assert kept.fetched_at > timezone.now() - timedelta(minutes=1)


@pytest.mark.django_db
def test_refreshes_stale_parental() -> None:
    old, fresh = _movies(2)
    _scores([old], fetched_days=1, parental_days=91)
    _scores([fresh], fetched_days=1, parental_days=89)
    client = FakeClient()
    assert mdblist_sync.run(client)["parental"] == 1
    assert client.calls == [("movie", old.tmdb_id)]
    assert MovieScores.objects.get(movie=old).parental_age == 12


@pytest.mark.django_db
def test_skips_adult_and_missing() -> None:
    _movies(1, is_adult=True)
    Movie.objects.create(tmdb_id=5, title="Gone", tmdb_missing=True)
    client = FakeClient()
    mdblist_sync.run(client)
    assert client.calls == []


@pytest.mark.django_db
def test_stops_on_429() -> None:
    now = timezone.now()
    a, b, c = _movies(3)
    client = FakeClient()
    client.fail_on[2] = mdblist.MdblistRateLimited(60)
    assert mdblist_sync.run(client, now=now)["new"] == 1
    assert len(client.calls) == 2
    assert list(MovieScores.objects.values_list("movie", flat=True)) == [c.pk]
    # Immediate re-run inside Retry-After cooldown makes zero API calls.
    blocked = FakeClient()
    assert mdblist_sync.run(blocked, now=now) == {"new": 0, "refreshed": 0, "parental": 0}
    assert blocked.calls == []
    # Once cooldown passes, sync resumes right where it left off.
    again = FakeClient()
    mdblist_sync.run(again, now=now + timedelta(seconds=61))
    assert again.calls[0] == ("movie", b.tmdb_id)
    assert a.pk  # oldest comes last


@pytest.mark.django_db
def test_stops_when_unavailable(caplog: pytest.LogCaptureFixture) -> None:
    _movies(3)
    client = FakeClient()
    client.fail_on[1] = mdblist.MdblistUnavailable("MDBList answered 503")
    assert mdblist_sync.run(client)["new"] == 0
    assert len(client.calls) == 1
    assert "503" in caplog.text


@pytest.mark.django_db
def test_respects_daily_budget() -> None:
    SiteSetting.objects.update_or_create(key="mdblist.daily_budget", defaults={"value": "2"})
    _movies(5)
    client = FakeClient()
    mdblist_sync.run(client)
    assert len(client.calls) == 2


@pytest.mark.django_db
def test_stops_when_shared_key_nearly_used_up() -> None:
    now = timezone.now()
    _movies(5)
    client = FakeClient()
    original = client.movie

    def movie(tmdb_id: int) -> dict[str, Any] | None:
        client.remaining = mdblist_sync.KEY_RESERVE
        return original(tmdb_id)

    client.movie = movie  # type: ignore[method-assign]
    mdblist_sync.run(client, now=now)
    assert len(client.calls) == 1
    # A subsequent sync run the same day must not drain past KEY_RESERVE.
    second = FakeClient()
    mdblist_sync.run(second, now=now + timedelta(minutes=5))
    assert second.calls == []
    # After UTC midnight, the next day's sync resumes.
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    third = FakeClient()
    mdblist_sync.run(third, now=tomorrow)
    assert len(third.calls) == 4


@pytest.mark.django_db
def test_unknown_movie_not_retried_hourly() -> None:
    (m,) = _movies(1)
    client = FakeClient()
    client.unknown.add(m.tmdb_id)
    mdblist_sync.run(client)
    assert MovieScores.objects.get(movie=m).fetched_at is not None
    again = FakeClient()
    mdblist_sync.run(again)
    assert again.calls == []


@pytest.mark.django_db
def test_task_noop_without_key(settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = ""
    _movies(1)

    def boom() -> None:
        raise AssertionError("no client without a key")

    monkeypatch.setattr(mdblist, "get_client", boom)
    tasks.sync_mdblist()
    assert not MovieScores.objects.exists()


@pytest.mark.django_db
def test_task_runs_sync(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _movies(1)
    monkeypatch.setattr(mdblist, "get_client", FakeClient)
    tasks.sync_mdblist()
    assert MovieScores.objects.count() == 1


@pytest.mark.django_db
def test_import_queues_sync(
    tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    with django_capture_on_commit_callbacks(execute=True):
        import_movie(603)
    jobs = [j for j in procrastinate_app.connector.jobs.values()]
    assert [j["queueing_lock"] for j in jobs if j["task_name"] == "catalog.sync_mdblist"] == [
        "catalog.sync_mdblist"
    ]


@pytest.mark.django_db
def test_import_without_key_queues_nothing(
    settings, tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    settings.MDBLIST_API_KEY = ""
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    with django_capture_on_commit_callbacks(execute=True):
        import_movie(603)
    names = {j["task_name"] for j in procrastinate_app.connector.jobs.values()}
    assert "catalog.sync_mdblist" not in names


def test_sync_is_periodic(procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    crons = {
        t.task.name: t.cron for t in procrastinate_app.periodic_registry.periodic_tasks.values()
    }
    assert crons["catalog.sync_mdblist"] == "35 * * * *"


@pytest.mark.django_db
def test_resumes_with_the_same_client_after_rate_limit() -> None:
    """get_client() lives for the worker's lifetime: a stale count must not block later runs."""
    now = timezone.now()
    _movies(2)
    client = FakeClient()
    client.fail_on[1] = mdblist.MdblistRateLimited(60)
    client.remaining = 0  # the 429 said so
    mdblist_sync.run(client, now=now)
    client.calls.clear()
    client.fail_on.clear()
    mdblist_sync.run(client, now=now + timedelta(seconds=61))
    assert len(client.calls) == 2


@pytest.mark.django_db
def test_ratings_refresh_runs_before_backfill() -> None:
    SiteSetting.objects.update_or_create(key="mdblist.daily_budget", defaults={"value": "1"})
    stale = _movies(3)
    _scores(stale, fetched_days=8, parental_days=1)
    Movie.objects.create(tmdb_id=77, title="New")
    client = FakeClient()
    mdblist_sync.run(client)
    assert [kind for kind, _ in client.calls] == ["movies"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "data",
    [
        {"ratings": [{"source": "imdb", "value": 10**400, "votes": 10**400}]},
        {"ratings": [], "parental": {"age": 10**400, "categories": 7}},
        {"ratings": [], "parental": {"categories": [{"key": "violence", "score": 10**400}]}},
    ],
)
def test_odd_payload_does_not_crash_run(data) -> None:  # type: ignore[no-untyped-def]
    _movies(2)
    client = FakeClient()
    client.movie = lambda tmdb_id: data  # type: ignore[method-assign]
    assert mdblist_sync.run(client)["new"] == 2


@pytest.mark.django_db
def test_batch_with_odd_ids_does_not_crash() -> None:
    movies = _movies(2)
    _scores(movies, fetched_days=8, parental_days=1)
    client = FakeClient()
    client.movies = lambda ids: [  # type: ignore[method-assign]
        {"ids": {"tmdb": [1, 2]}, "ratings": []},
        {"ids": {"tmdb": str(ids[0])}, "ratings": []},
        {"ids": {"tmdb": ids[1]}, "ratings": _ratings(77)},
    ]
    assert mdblist_sync.run(client)["refreshed"] == 2
    assert MovieScores.objects.get(movie=movies[1]).rt_critic == 77


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "level"),
    [
        (mdblist.MdblistUnavailable("MDBList answered 401"), "WARNING"),
        (mdblist.MdblistRateLimited(60), "INFO"),
        (mdblist.MdblistBudgetExhausted("MDBList daily budget of 800 used"), "INFO"),
    ],
)
def test_failures_logged_louder_than_limits(caplog, error, level) -> None:  # type: ignore[no-untyped-def]
    _movies(1)
    client = FakeClient()
    client.fail_on[1] = error
    with caplog.at_level("INFO", logger="thelist.catalog.mdblist_sync"):
        mdblist_sync.run(client)
    stops = [r for r in caplog.records if "stopped early" in r.getMessage()]
    assert [r.levelname for r in stops] == [level]
