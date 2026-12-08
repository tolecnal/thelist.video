"""Shared TMDB request budget (spec §10): a token bucket and a circuit breaker in Valkey.

Both live in Valkey so every app and worker process shares one budget. Both fail
*closed*: if Valkey can't be reached they raise BudgetUnavailable, and the caller does
not talk to TMDB unmetered. Times are wall-clock seconds (comparable across processes).
"""

import time
from collections.abc import Callable
from typing import Any

from django.core.cache import cache

from thelist.core.site_settings import get_setting


class BudgetError(Exception):
    pass


class BudgetExhausted(BudgetError):
    """No token became available within max_wait."""


class BudgetUnavailable(BudgetError):
    """Valkey is unreachable, so the budget can't be checked."""


class CircuitOpen(BudgetError):
    """Too many recent TMDB failures; calls are paused until the cooldown ends."""


# Refill then take one token, atomically. Returns {taken (0/1), wait seconds, tokens}.
_TAKE = """
local rate = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local take = tonumber(ARGV[4])
local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts = tonumber(state[2]) or now
if now > ts then
  tokens = math.min(capacity, tokens + (now - ts) * rate)
  ts = now
end
local taken = 0
local wait = 0
if take > 0 then
  if tokens >= 0.999999 then
    tokens = math.max(0, tokens - 1)
    taken = 1
  else
    wait = math.max((1 - tokens) / rate, 0.001)
  end
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(ts))
redis.call('EXPIRE', KEYS[1], 3600)
return {taken, tostring(wait), tostring(tokens)}
"""


def _valkey() -> Any:
    return cache._cache.get_client(write=True)  # type: ignore[attr-defined]


Clock = Callable[[], float]
Sleep = Callable[[float], None]


class TokenBucket:
    def __init__(self, name: str = "tmdb", *, client: Any = None, rate: int | None = None):
        self.key = f"budget:{name}:bucket"
        self._client = client
        self._rate = rate

    @property
    def client(self) -> Any:
        return self._client if self._client is not None else _valkey()

    @property
    def rate(self) -> int:
        return self._rate or int(get_setting("tmdb.requests_per_second"))

    def _run(self, now: float, take: int) -> tuple[bool, float, float]:
        rate = self.rate
        try:
            taken, wait, tokens = self.client.eval(_TAKE, 1, self.key, rate, rate, now, take)
        except Exception as e:  # redis.RedisError, OSError: fail closed
            raise BudgetUnavailable(str(e)) from e
        return bool(int(taken)), float(wait), float(tokens)

    def acquire(
        self, max_wait: float, *, sleep: Sleep = time.sleep, now: Clock = time.time
    ) -> None:
        waited = 0.0
        while True:
            taken, wait, _ = self._run(now(), 1)
            if taken:
                return
            if waited + wait > max_wait:
                raise BudgetExhausted(f"TMDB budget exhausted (waited {waited:.2f}s)")
            sleep(wait)
            waited += wait

    def headroom(self, *, now: Clock = time.time) -> float:
        return self._run(now(), 0)[2]


class CircuitBreaker:
    def __init__(
        self, name: str = "tmdb", *, threshold: int = 5, cooldown: int = 60, client: Any = None
    ):
        self.failures_key = f"budget:{name}:failures"
        self.open_key = f"budget:{name}:open_until"
        self.threshold = threshold
        self.cooldown = cooldown
        self._client = client

    @property
    def client(self) -> Any:
        return self._client if self._client is not None else _valkey()

    def check(self, *, now: Clock = time.time) -> None:
        try:
            open_until = self.client.get(self.open_key)
        except Exception as e:
            raise BudgetUnavailable(str(e)) from e
        if open_until is not None and float(open_until) > now():
            raise CircuitOpen(f"TMDB paused until {float(open_until):.0f}")

    def record_success(self) -> None:
        try:
            self.client.delete(self.failures_key)
        except Exception as e:
            raise BudgetUnavailable(str(e)) from e

    def record_failure(self, *, now: Clock = time.time) -> None:
        try:
            pipe = self.client.pipeline()
            pipe.incr(self.failures_key)
            pipe.expire(self.failures_key, self.cooldown * 10)
            failures = int(pipe.execute()[0])
            if failures >= self.threshold:
                self.client.set(self.open_key, now() + self.cooldown, ex=self.cooldown + 5)
                self.client.delete(self.failures_key)
        except Exception as e:
            raise BudgetUnavailable(str(e)) from e
