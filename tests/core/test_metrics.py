import logging
import time
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from thelist.catalog.models import TmdbCall
from thelist.catalog.tasks import prune_tmdb_calls
from thelist.core import metrics, tasks
from thelist.core.models import MetricFlush, MetricRollup

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean() -> None:
    cache.clear()
    metrics._last_warning = 0.0


def _minute_ago(n: int = 5):  # type: ignore[no-untyped-def]
    return (timezone.now() - timedelta(minutes=n)).replace(second=0, microsecond=0)


def _pending_entries() -> list[bytes]:
    client = metrics._valkey()
    out: list[bytes] = []
    for key in client.scan_iter("metrics:req:*"):
        out.extend(client.lrange(key, 0, -1))
    return out


def test_middleware_records_route_name_not_path() -> None:
    c = Client()
    for i in range(50):
        c.get(f"/l/some-list-{i}-aaaaaa{chr(97 + i % 26)}{chr(97 + i // 26)}/")
    entries = [e.decode().split("|") for e in _pending_entries()]
    assert len(entries) == 50
    assert {e[0] for e in entries} == {"lists:detail"}
    assert {e[1] for e in entries} == {"GET"}


def test_middleware_skips_static_and_health() -> None:
    c = Client()
    for path in ("/static/x.css", "/media/x.jpg", "/healthz", "/readyz"):
        c.get(path)
    assert _pending_entries() == []
    c.get("/no/such/page/")
    assert [e.decode().split("|")[0] for e in _pending_entries()] == ["unmatched"]


def test_middleware_fails_open_when_valkey_down(monkeypatch, caplog) -> None:
    def boom():  # type: ignore[no-untyped-def]
        raise ConnectionError("valkey down")

    monkeypatch.setattr(metrics, "_valkey", boom)
    with caplog.at_level(logging.WARNING, logger="thelist.core.metrics"):
        assert Client().get("/privacy/").status_code == 200
        assert Client().get("/terms/").status_code == 200
    assert len([r for r in caplog.records if r.name == "thelist.core.metrics"]) == 1


def test_percentiles_nearest_rank() -> None:
    assert metrics.percentiles(list(range(1, 101))) == (50, 95, 99)
    assert metrics.percentiles([]) == (0, 0, 0)
    assert metrics.percentiles([7]) == (7, 7, 7)


def test_rollup_requests_and_idempotent() -> None:
    minute = _minute_ago()
    metrics.record("lists:detail", "GET", 200, 10, at=minute)
    metrics.record("lists:detail", "GET", 404, 20, at=minute)
    metrics.record("lists:detail", "GET", 500, 30, at=minute)
    metrics.record("lists:detail", "GET", 200, 5)  # current minute: left for later
    tasks.rollup_metrics(timestamp=int(time.time()))
    tasks.rollup_metrics(timestamp=int(time.time()))
    [row] = MetricRollup.objects.filter(kind="request")
    assert (row.key, row.method, row.minute) == ("lists:detail", "GET", minute)
    assert (row.count, row.errors, row.status_4xx, row.status_429) == (3, 1, 1, 0)
    assert (row.p50_ms, row.p95_ms, row.p99_ms) == (20, 30, 30)
    assert MetricFlush.objects.filter(minute=minute).exists()
    assert len(_pending_entries()) == 1


def test_rollup_crash_mid_flush_no_double_count() -> None:
    minute = _minute_ago()
    MetricRollup.objects.create(kind="request", minute=minute, key="k", method="GET", count=2)
    MetricFlush.objects.create(minute=minute)
    client = metrics._valkey()
    client.rpush(f"metrics:req:processing:{minute:%Y%m%d%H%M}", "k|GET|200|5")
    tasks.rollup_metrics(timestamp=int(time.time()))
    assert MetricRollup.objects.get().count == 2
    assert _pending_entries() == []


def test_rollup_tmdb_from_calls() -> None:
    minute = _minute_ago()
    for status, retries in ((200, 0), (404, 0), (429, 2), (500, 0), (0, 1)):
        call = TmdbCall.objects.create(
            endpoint="movie", status=status, latency_ms=100, retries=retries
        )
        TmdbCall.objects.filter(pk=call.pk).update(created_at=minute + timedelta(seconds=10))
    tasks.rollup_metrics(timestamp=int(time.time()))
    tasks.rollup_metrics(timestamp=int(time.time()))
    [row] = MetricRollup.objects.filter(kind="tmdb")
    assert (row.key, row.count, row.errors, row.status_4xx, row.status_429, row.retries) == (
        "movie",
        5,
        2,
        2,
        1,
        3,
    )


def test_rollup_tmdb_groups_by_source() -> None:
    minute = _minute_ago()
    for src in ("refresh_movie", "refresh_movie", "import_movie"):
        call = TmdbCall.objects.create(
            endpoint="/3/movie/{id}", source=src, status=200, latency_ms=50
        )
        TmdbCall.objects.filter(pk=call.pk).update(created_at=minute + timedelta(seconds=5))
    tasks.rollup_metrics(timestamp=int(time.time()))
    rows = {
        r.method: r.count
        for r in MetricRollup.objects.filter(kind="tmdb", key="/3/movie/{id}", minute=minute)
    }
    assert rows == {"refresh_movie": 2, "import_movie": 1}


def test_metrics_have_no_user_or_ip() -> None:
    names = {f.name for f in MetricRollup._meta.get_fields()}
    assert names == {
        "id",
        "kind",
        "minute",
        "key",
        "method",
        "count",
        "errors",
        "status_4xx",
        "status_429",
        "retries",
        "p50_ms",
        "p95_ms",
        "p99_ms",
    }
    Client().get("/privacy/", REMOTE_ADDR="203.0.113.77")
    assert all(b"203.0.113" not in e for e in _pending_entries())


def test_metrics_normalizes_unknown_http_methods() -> None:
    minute = _minute_ago()
    metrics.record("core:about", "A|B", 200, 10, at=minute)
    metrics.record("core:about", "WEIRD123", 200, 15, at=minute)
    tasks.rollup_metrics(timestamp=int(time.time()))
    [row] = MetricRollup.objects.filter(kind="request", minute=minute)
    assert row.key == "core:about"
    assert row.method == "OTHER"
    assert row.count == 2


def test_prune_metrics_90_days() -> None:
    old = timezone.now() - timedelta(days=91)
    new = timezone.now() - timedelta(days=89)
    for m in (old, new):
        MetricRollup.objects.create(kind="request", minute=m, key="k", method="GET")
        MetricFlush.objects.create(minute=m)
    tasks.prune_metrics(timestamp=0)
    assert list(MetricRollup.objects.values_list("minute", flat=True)) == [new]
    assert list(MetricFlush.objects.values_list("minute", flat=True)) == [new]


def test_prune_tmdb_calls_keeps_2_days() -> None:
    old = TmdbCall.objects.create(endpoint="movie", status=200, latency_ms=1)
    new = TmdbCall.objects.create(endpoint="movie", status=200, latency_ms=1)
    TmdbCall.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=3))
    TmdbCall.objects.filter(pk=new.pk).update(created_at=timezone.now() - timedelta(days=1))
    prune_tmdb_calls(timestamp=0)
    assert list(TmdbCall.objects.values_list("pk", flat=True)) == [new.pk]


def test_metrics_skip_while_valkey_down(monkeypatch) -> None:
    attempts: list[int] = []

    def boom():  # type: ignore[no-untyped-def]
        attempts.append(1)
        raise ConnectionError("valkey down")

    monkeypatch.setattr(metrics, "_valkey", boom)
    monkeypatch.setattr(metrics, "_paused_until", 0.0)
    metrics.record("a", "GET", 200, 1)
    metrics.record("a", "GET", 200, 1)
    assert len(attempts) == 1  # the second call doesn't wait on a dead server


def test_metrics_resume_after_pause(monkeypatch) -> None:
    attempts: list[int] = []
    now = [1000.0]

    def boom():  # type: ignore[no-untyped-def]
        attempts.append(1)
        raise ConnectionError("valkey down")

    monkeypatch.setattr(metrics, "_valkey", boom)
    monkeypatch.setattr(metrics, "_paused_until", 0.0)
    monkeypatch.setattr(metrics.time, "monotonic", lambda: now[0])
    metrics.record("a", "GET", 200, 1)
    now[0] += 29
    metrics.record("a", "GET", 200, 1)
    assert len(attempts) == 1
    now[0] += 2  # past the 30 s pause
    metrics.record("a", "GET", 200, 1)
    assert len(attempts) == 2


def test_rollup_has_run_lock() -> None:
    from thelist.core.tasks import rollup_metrics

    assert rollup_metrics.lock == "core.rollup_metrics"
