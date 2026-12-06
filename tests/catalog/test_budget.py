import uuid

import pytest
import redis
from django.core.cache import cache
from redis.backoff import NoBackoff
from redis.retry import Retry

from thelist.catalog.budget import (
    BudgetExhausted,
    BudgetUnavailable,
    CircuitBreaker,
    CircuitOpen,
    TokenBucket,
)
from thelist.core.models import SiteSetting


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


@pytest.fixture
def name() -> str:
    return f"test-{uuid.uuid4().hex}"


@pytest.fixture(autouse=True)
def _clear() -> None:
    cache.clear()


def _rate(n: int) -> None:
    SiteSetting.objects.update_or_create(key="tmdb.requests_per_second", defaults={"value": n})


@pytest.mark.django_db
def test_bucket_allows_burst_up_to_rate(name) -> None:
    _rate(5)
    clock, bucket = Clock(), TokenBucket(name)
    for _ in range(5):
        bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    with pytest.raises(BudgetExhausted):
        bucket.acquire(0, sleep=clock.sleep, now=clock.now)


@pytest.mark.django_db
def test_bucket_refills_over_time(name) -> None:
    _rate(5)
    clock, bucket = Clock(), TokenBucket(name)
    for _ in range(5):
        bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    clock.t += 0.4  # 2 tokens back at 5/s
    bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    with pytest.raises(BudgetExhausted):
        bucket.acquire(0, sleep=clock.sleep, now=clock.now)


@pytest.mark.django_db
def test_bucket_waits_up_to_max_wait(name) -> None:
    _rate(5)
    clock, bucket = Clock(), TokenBucket(name)
    for _ in range(5):
        bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    bucket.acquire(1.0, sleep=clock.sleep, now=clock.now)
    assert clock.sleeps and sum(clock.sleeps) == pytest.approx(0.2, abs=0.01)


@pytest.mark.django_db
def test_bucket_gives_up_after_max_wait(name) -> None:
    _rate(1)
    clock, bucket = Clock(), TokenBucket(name)
    bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    with pytest.raises(BudgetExhausted):
        bucket.acquire(0.5, sleep=clock.sleep, now=clock.now)
    assert sum(clock.sleeps) <= 0.5


@pytest.mark.django_db
def test_bucket_rate_follows_site_setting(name) -> None:
    _rate(2)
    clock, bucket = Clock(), TokenBucket(name)
    bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    with pytest.raises(BudgetExhausted):
        bucket.acquire(0, sleep=clock.sleep, now=clock.now)
    assert bucket.headroom(now=clock.now) == pytest.approx(0, abs=0.01)


@pytest.mark.django_db
def test_breaker_opens_after_threshold(name) -> None:
    clock, cb = Clock(), CircuitBreaker(name, threshold=3, cooldown=60)
    for _ in range(2):
        cb.record_failure(now=clock.now)
    cb.check(now=clock.now)
    cb.record_failure(now=clock.now)
    with pytest.raises(CircuitOpen):
        cb.check(now=clock.now)


@pytest.mark.django_db
def test_breaker_closes_after_cooldown(name) -> None:
    clock, cb = Clock(), CircuitBreaker(name, threshold=1, cooldown=60)
    cb.record_failure(now=clock.now)
    clock.t += 61
    cb.check(now=clock.now)


@pytest.mark.django_db
def test_success_resets_failures(name) -> None:
    clock, cb = Clock(), CircuitBreaker(name, threshold=2, cooldown=60)
    cb.record_failure(now=clock.now)
    cb.record_success()
    cb.record_failure(now=clock.now)
    cb.check(now=clock.now)


def test_valkey_down_fails_closed(name) -> None:
    dead = redis.Redis(
        host="127.0.0.1", port=1, socket_connect_timeout=0.2, retry=Retry(NoBackoff(), 0)
    )
    with pytest.raises(BudgetUnavailable):
        TokenBucket(name, client=dead, rate=5).acquire(0)
    with pytest.raises(BudgetUnavailable):
        CircuitBreaker(name, client=dead).check()
