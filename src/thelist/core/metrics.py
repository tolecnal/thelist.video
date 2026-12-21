"""Request metrics (spec §13): per-minute samples in Valkey, rolled up into Postgres.

A sample is ``"route|method|status|ms"``: the URL pattern name, never the path, and no
user or IP. Metrics must never break a request, so every Valkey error is swallowed.
"""

import logging
import math
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from django.core.cache import cache
from django.db import transaction
from django.db.models import Max
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

logger = logging.getLogger(__name__)

PREFIX = "metrics:req:"
PROCESSING = PREFIX + "processing:"
KEY_TTL = 3600
SKIP_PREFIXES = ("/static/", "/media/", "/healthz", "/readyz")
TMDB_WINDOW = timedelta(days=2)
_last_warning = 0.0
PAUSE_SECONDS = 30
_paused_until = 0.0  # after a failure, skip recording for a while (time.monotonic)


def _valkey() -> Any:
    return cache._cache.get_client(write=True)  # type: ignore[attr-defined]


def _stamp(minute: datetime) -> str:
    return minute.astimezone(UTC).strftime("%Y%m%d%H%M")


def _warn(exc: Exception) -> None:
    global _last_warning
    now = time.time()
    if now - _last_warning >= 60:
        _last_warning = now
        logger.warning("Request metrics not recorded: %s", exc)


ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


def record(key: str, method: str, status: int, ms: int, at: datetime | None = None) -> None:
    """Count one request. While Valkey is down, requests don't each wait to find out."""
    global _paused_until
    if time.monotonic() < _paused_until:
        return
    clean_method = method if method in ALLOWED_METHODS else "OTHER"
    name = PREFIX + _stamp(at or timezone.now())
    try:
        pipe = _valkey().pipeline()
        pipe.rpush(name, f"{key[:100]}|{clean_method}|{status}|{ms}")
        pipe.expire(name, KEY_TTL)
        pipe.execute()
    except Exception as exc:
        _paused_until = time.monotonic() + PAUSE_SECONDS
        _warn(exc)


class RequestMetricsMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path.startswith(SKIP_PREFIXES):
            return self.get_response(request)
        start = time.perf_counter()
        response = self.get_response(request)
        ms = int((time.perf_counter() - start) * 1000)
        match = getattr(request, "resolver_match", None)
        key = match.view_name if match is not None and match.view_name else "unmatched"
        record(key, request.method or "", response.status_code, ms)
        return response


def percentiles(values: list[int]) -> tuple[int, int, int]:
    """Nearest-rank p50, p95 and p99."""
    if not values:
        return (0, 0, 0)
    ordered = sorted(values)

    def rank(p: int) -> int:
        return ordered[max(1, math.ceil(p / 100 * len(ordered))) - 1]

    return (rank(50), rank(95), rank(99))


def _stats(samples: Iterable[tuple[int, int, int]]) -> dict[str, int]:
    """Aggregate ``(status, ms, retries)`` samples; status 0 is a network error."""
    rows = list(samples)
    p50, p95, p99 = percentiles([ms for _, ms, _ in rows])
    return {
        "count": len(rows),
        "errors": sum(1 for s, _, _ in rows if s >= 500 or s == 0),
        "status_4xx": sum(1 for s, _, _ in rows if 400 <= s < 500),
        "status_429": sum(1 for s, _, _ in rows if s == 429),
        "retries": sum(r for _, _, r in rows),
        "p50_ms": p50,
        "p95_ms": p95,
        "p99_ms": p99,
    }


def rollup_requests(current: datetime) -> None:
    """Move every finished minute from Valkey into MetricRollup, exactly once."""
    from thelist.core.models import MetricFlush, MetricRollup

    client = _valkey()
    stamps: set[str] = set()
    for raw in client.scan_iter(PREFIX + "*"):
        stamps.add(raw.decode().rsplit(":", 1)[1])
    for stamp in sorted(stamps):
        minute = datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=UTC)
        if minute >= current:
            continue
        plain, processing = PREFIX + stamp, PROCESSING + stamp
        if MetricFlush.objects.filter(minute=minute).exists():
            client.delete(plain, processing)
            continue
        if client.exists(plain):
            if client.exists(processing):  # a crashed run left one; fold late samples in
                late = client.lrange(plain, 0, -1)
                if late:
                    client.rpush(processing, *late)
                client.delete(plain)
            else:
                client.rename(plain, processing)
        groups: dict[tuple[str, str], list[tuple[int, int, int]]] = defaultdict(list)
        for entry in client.lrange(processing, 0, -1):
            key, method, status, ms = entry.decode().rsplit("|", 3)
            groups[(key, method)].append((int(status), int(ms), 0))
        with transaction.atomic():
            MetricRollup.objects.bulk_create(
                [
                    MetricRollup(kind="request", minute=minute, key=k, method=m, **_stats(s))
                    for (k, m), s in groups.items()
                ]
            )
            MetricFlush.objects.create(minute=minute)
        client.delete(processing)


def rollup_tmdb(current: datetime) -> None:
    """Recompute TMDB rollups from TmdbCall rows (idempotent: the rows are the source)."""
    from thelist.catalog.models import TmdbCall
    from thelist.core.models import MetricRollup

    start = current - TMDB_WINDOW
    latest = MetricRollup.objects.filter(kind="tmdb").aggregate(m=Max("minute"))["m"]
    if latest is not None:  # minutes before the last rollup are final; keep a little slack
        start = max(start, latest - timedelta(minutes=5))
    groups: dict[tuple[datetime, str, str], list[tuple[int, int, int]]] = defaultdict(list)
    calls = TmdbCall.objects.filter(created_at__gte=start, created_at__lt=current)
    for endpoint, source, status, ms, retries, created in calls.values_list(
        "endpoint", "source", "status", "latency_ms", "retries", "created_at"
    ):
        groups[(created.replace(second=0, microsecond=0), endpoint, source)].append(
            (status, ms, retries)
        )
    for (minute, endpoint, source), samples in groups.items():
        MetricRollup.objects.update_or_create(
            kind="tmdb",
            minute=minute,
            key=endpoint[:100],
            method=source[:40],
            defaults=_stats(samples),
        )
