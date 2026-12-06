"""The one TMDB client (spec §10). No other module talks to TMDB.

Every call:
- takes a token from the shared budget (TokenBucket) and respects the circuit breaker;
- honours 429 Retry-After, backs off with jitter on 5xx/timeouts (max 3 attempts);
- is recorded as one TmdbCall row (endpoint, status, latency, bytes, retries).
"""

import random
import time
from collections.abc import Callable
from datetime import date
from importlib.metadata import version
from typing import Any, TypedDict

import httpx
from django.conf import settings

from thelist.catalog.budget import (
    BudgetExhausted,
    BudgetUnavailable,
    CircuitBreaker,
    CircuitOpen,
    TokenBucket,
)
from thelist.catalog.models import TmdbCall

API_BASE = "https://api.themoviedb.org"
IMAGE_BASE = "https://image.tmdb.org/t/p/original"
USER_AGENT = f"thelist.movie/{version('thelist')} (+https://thelist.movie/about/)"
MAX_CHANGES_DAYS = 14
BACKOFF_BASE = 0.5


class TmdbError(Exception):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class TmdbNotFound(TmdbError):
    """TMDB answered 404."""


class TmdbBusy(TmdbError):
    """Our budget for TMDB is used up (or can't be checked); try again shortly."""


class TmdbUnavailable(TmdbError):
    """TMDB is failing (5xx/timeouts) or the circuit breaker is open."""


class ClientOptions(TypedDict):
    max_wait: float
    timeout: float
    retry_after_cap: float


def client_options(*, interactive: bool) -> ClientOptions:
    """Web requests fail fast; the worker waits longer."""
    if interactive:
        return {"max_wait": 1.0, "timeout": 5.0, "retry_after_cap": 2.0}
    return {"max_wait": 30.0, "timeout": 20.0, "retry_after_cap": 60.0}


class TmdbClient:
    max_attempts = 3

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        bucket: TokenBucket | None = None,
        breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_wait: float = 30.0,
        timeout: float = 20.0,
        retry_after_cap: float = 60.0,
    ) -> None:
        self.http = httpx.Client(
            transport=transport,
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            },
        )
        self.bucket = bucket or TokenBucket()
        self.breaker = breaker or CircuitBreaker()
        self.sleep = sleep
        self.max_wait = max_wait
        self.retry_after_cap = retry_after_cap

    # -- public API ---------------------------------------------------------------

    def search_movies(self, query: str, page: int = 1) -> dict[str, Any]:
        params = {"query": query, "page": page, "include_adult": "false"}
        return self._json("/3/search/movie", "/3/search/movie", params)

    def movie(self, tmdb_id: int) -> dict[str, Any]:
        params = {
            "append_to_response": "images,release_dates,external_ids",
            "include_image_language": "en,null",
        }
        return self._json("/3/movie/{id}", f"/3/movie/{int(tmdb_id)}", params)

    def changed_movie_ids(self, start: date, end: date) -> set[int]:
        if (end - start).days > MAX_CHANGES_DAYS or end < start:
            raise ValueError(f"Changes window must be 0-{MAX_CHANGES_DAYS} days.")
        ids: set[int] = set()
        page, total = 1, 1
        while page <= total:
            params = {"start_date": start.isoformat(), "end_date": end.isoformat(), "page": page}
            data = self._json("/3/movie/changes", "/3/movie/changes", params)
            ids.update(int(r["id"]) for r in data.get("results", []))
            total = int(data.get("total_pages") or 1)
            page += 1
        return ids

    def image(self, file_path: str) -> bytes:
        return self._request("image", f"{IMAGE_BASE}{file_path}", None).content

    # -- internals ----------------------------------------------------------------

    def _json(self, label: str, path: str, params: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = self._request(label, f"{API_BASE}{path}", params).json()
        return data

    def _gate(self) -> None:
        try:
            self.breaker.check()
            self.bucket.acquire(self.max_wait, sleep=self.sleep)
        except CircuitOpen as e:
            raise TmdbUnavailable(str(e)) from e
        except (BudgetExhausted, BudgetUnavailable) as e:
            raise TmdbBusy(str(e)) from e

    def _failure(self) -> None:
        try:
            self.breaker.record_failure()
        except BudgetUnavailable as e:
            raise TmdbBusy(str(e)) from e

    def _success(self) -> None:
        try:
            self.breaker.record_success()
        except BudgetUnavailable as e:
            raise TmdbBusy(str(e)) from e

    def _backoff(self, attempt: int) -> float:
        return float(BACKOFF_BASE * (1 << attempt)) + random.uniform(0, BACKOFF_BASE)  # noqa: S311

    def _request(self, label: str, url: str, params: dict[str, Any] | None) -> httpx.Response:
        started = time.perf_counter()
        status, size, retries, sent = 0, 0, 0, False
        try:
            for attempt in range(self.max_attempts):
                last = attempt == self.max_attempts - 1
                if attempt:
                    retries += 1
                self._gate()
                sent = True
                try:
                    response = self.http.get(url, params=params)
                except httpx.TransportError as e:  # timeouts, connection errors
                    status = 0
                    self._failure()
                    if last:
                        raise TmdbUnavailable(f"TMDB unreachable: {e}") from e
                    self.sleep(self._backoff(attempt))
                    continue
                status, size = response.status_code, len(response.content)
                if status == 429:
                    wait = _retry_after(response)
                    if last or wait > self.retry_after_cap:
                        raise TmdbBusy("TMDB asked us to slow down.", status)
                    self.sleep(wait)
                    continue
                if status >= 500:
                    self._failure()
                    if last:
                        raise TmdbUnavailable(f"TMDB error {status}", status)
                    self.sleep(self._backoff(attempt))
                    continue
                self._success()
                if status == 404:
                    raise TmdbNotFound("Not found on TMDB", status)
                if status >= 400:
                    raise TmdbError(f"TMDB rejected the request ({status})", status)
                return response
            raise TmdbUnavailable("TMDB retries exhausted")  # pragma: no cover
        finally:
            if sent:
                _record(label, status, started, size, retries)


def _record(label: str, status: int, started: float, size: int, retries: int) -> None:
    TmdbCall.objects.create(
        endpoint=label,
        status=status,
        latency_ms=int((time.perf_counter() - started) * 1000),
        bytes=size,
        retries=retries,
    )


def _retry_after(response: httpx.Response) -> float:
    try:
        return max(0.0, float(response.headers.get("Retry-After", "1")))
    except ValueError:
        return 1.0


def get_client(*, interactive: bool) -> TmdbClient:
    return TmdbClient(settings.TMDB_READ_TOKEN, **client_options(interactive=interactive))
