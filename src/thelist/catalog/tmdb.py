"""The one TMDB client (spec §10). No other module talks to TMDB.

Every call:
- takes a token from the shared budget (TokenBucket) and respects the circuit breaker;
- honours 429 Retry-After, backs off with jitter on 5xx/timeouts (max 3 attempts);
- is recorded as one TmdbCall row (endpoint, status, latency, bytes, retries).

Images (image.tmdb.org) and the API have separate circuit breakers, so a failing image
CDN doesn't pause search. Each process keeps one connection pool per kind of client.
"""

import logging
import random
import re
import threading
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
IMAGE_ROOT = "https://image.tmdb.org/t/p/"
IMAGE_BASE = f"{IMAGE_ROOT}original"
USER_AGENT = f"thelist.video/{version('thelist')} (+https://thelist.video/about/)"
MAX_CHANGES_DAYS = 14
# TMDB's /3/movie/changes endpoint rejects page > 1000 with HTTP 400 even if total_pages > 1000.
MAX_CHANGES_PAGES = 1000
BACKOFF_BASE = 0.5
logger = logging.getLogger(__name__)
# TMDB image paths look like "/kqjL17yufvn9OVLyXYpvtyrFfak.jpg"; anything else is refused.
IMAGE_PATH_RE = re.compile(r"/[A-Za-z0-9_-]+\.(jpg|jpeg|png|webp)")
IMDB_ID_RE = re.compile(r"tt[0-9]{6,10}")
IMAGE_SIZES = frozenset({"w92", "w154", "w185", "w342", "w500", "w780", "original"})
MAX_IMAGE_BYTES = 15 * 1024 * 1024  # cap streamed poster downloads before Pillow decodes
# Cap on an API (JSON) response. The biggest movie with everything appended is ~200 KB.
MAX_API_BYTES = 4 * 1024 * 1024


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


class TmdbInvalidImage(TmdbError):
    """Invalid image path/size or response exceeding MAX_IMAGE_BYTES (do not retry)."""


class ClientOptions(TypedDict):
    max_wait: float
    timeout: float
    retry_after_cap: float
    max_attempts: int
    deadline: float | None


def client_options(*, interactive: bool) -> ClientOptions:
    """Web requests fail fast (2 attempts, 6 s overall); the worker waits longer."""
    if interactive:
        return {
            "max_wait": 1.0,
            "timeout": 5.0,
            "retry_after_cap": 2.0,
            "max_attempts": 2,
            "deadline": 6.0,
        }
    return {
        "max_wait": 30.0,
        "timeout": 20.0,
        "retry_after_cap": 60.0,
        "max_attempts": 3,
        "deadline": None,
    }


class TmdbClient:
    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        bucket: TokenBucket | None = None,
        breaker: CircuitBreaker | None = None,
        image_breaker: CircuitBreaker | None = None,
        http: httpx.Client | None = None,
        image_http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_wait: float = 30.0,
        timeout: float = 20.0,
        retry_after_cap: float = 60.0,
        max_attempts: int = 3,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        source: str = "",
    ) -> None:
        self.http = http or _new_http(token, timeout, transport)
        # image.tmdb.org is a public CDN: it gets no API token.
        self.image_http = image_http or _new_image_http(timeout, transport)
        self.bucket = bucket or TokenBucket()
        self.breaker = breaker or CircuitBreaker()
        self.image_breaker = image_breaker or CircuitBreaker("tmdb-images")
        self.sleep = sleep
        self.max_wait = max_wait
        self.retry_after_cap = retry_after_cap
        self.max_attempts = max_attempts
        self.deadline = deadline
        self.clock = clock
        self.source = source[:40]

    # -- public API ---------------------------------------------------------------

    def search_movies(self, query: str, page: int = 1) -> dict[str, Any]:
        params = {"query": query, "page": page, "include_adult": "false"}
        return self._json("/3/search/movie", "/3/search/movie", params)

    def movie(self, tmdb_id: int) -> dict[str, Any]:
        params = {
            "append_to_response": "images,release_dates,external_ids,credits,watch/providers",
            "include_image_language": "en,null",
        }
        return self._json("/3/movie/{id}", f"/3/movie/{int(tmdb_id)}", params)

    def find_by_imdb_id(self, imdb_id: str) -> int | None:
        if not IMDB_ID_RE.fullmatch(imdb_id):
            return None
        data = self._json(
            "/3/find/{external_id}",
            f"/3/find/{imdb_id}",
            {"external_source": "imdb_id"},
        )
        for movie in data.get("movie_results") or []:
            if not movie.get("adult") and movie.get("id"):
                return int(movie["id"])
        return None

    def changed_movie_ids(
        self, start: date, end: date, *, max_pages: int = MAX_CHANGES_PAGES
    ) -> set[int]:
        if (end - start).days > MAX_CHANGES_DAYS or end < start:
            raise ValueError(f"Changes window must be 0-{MAX_CHANGES_DAYS} days.")
        ids: set[int] = set()
        page, total = 1, 1
        truncated = False
        while page <= total:
            params = {"start_date": start.isoformat(), "end_date": end.isoformat(), "page": page}
            data = self._json("/3/movie/changes", "/3/movie/changes", params)
            ids.update(int(r["id"]) for r in data.get("results", []))
            raw_total = int(data.get("total_pages") or 1)
            if raw_total > max_pages and not truncated:
                truncated = True
                logger.warning(
                    "TMDB changes feed reported %s pages (> %s cap); truncating.",
                    raw_total,
                    max_pages,
                )
            total = min(raw_total, max_pages)
            page += 1
        return ids

    def image(self, file_path: str, size: str = "original") -> bytes:
        if size not in IMAGE_SIZES or not IMAGE_PATH_RE.fullmatch(file_path):
            raise TmdbInvalidImage(f"Refused TMDB image path {file_path!r} (size {size!r})")
        url = f"{IMAGE_ROOT}{size}{file_path}"
        return self._request_bytes("image", url, self.image_breaker, self.image_http)

    # -- internals ----------------------------------------------------------------

    def _json(self, label: str, path: str, params: dict[str, Any]) -> dict[str, Any]:
        response = self._request(label, f"{API_BASE}{path}", params, self.breaker)
        try:
            data: dict[str, Any] = response.json()
        except ValueError as e:  # e.g. an HTML error page from a CDN with status 200
            self._failure(self.breaker)
            raise TmdbUnavailable("TMDB sent an unreadable response", response.status_code) from e
        return data

    def _gate(self, breaker: CircuitBreaker) -> None:
        try:
            breaker.check()
            self.bucket.acquire(self.max_wait, sleep=self.sleep)
        except CircuitOpen as e:
            raise TmdbUnavailable(str(e)) from e
        except (BudgetExhausted, BudgetUnavailable) as e:
            raise TmdbBusy(str(e)) from e

    def _failure(self, breaker: CircuitBreaker) -> None:
        try:
            breaker.record_failure()
        except BudgetUnavailable as e:
            raise TmdbBusy(str(e)) from e

    def _success(self, breaker: CircuitBreaker) -> None:
        try:
            breaker.record_success()
        except BudgetUnavailable as e:
            raise TmdbBusy(str(e)) from e

    def _pause(self, wait: float, t0: float, error: type[TmdbError], message: str) -> None:
        """Sleep before a retry, unless that would overrun the overall deadline."""
        if self.deadline is not None and self.clock() - t0 + wait > self.deadline:
            raise error(message)
        self.sleep(wait)

    def _backoff(self, attempt: int) -> float:
        return float(BACKOFF_BASE * (1 << attempt)) + random.uniform(0, BACKOFF_BASE)  # noqa: S311

    def _request_bytes(
        self,
        label: str,
        url: str,
        breaker: CircuitBreaker,
        http: httpx.Client,
        max_bytes: int | None = None,
    ) -> bytes:
        """Stream an image download while enforcing a hard byte cap before buffering."""
        cap = MAX_IMAGE_BYTES if max_bytes is None else max_bytes
        started = time.perf_counter()
        status, size, retries, sent = 0, 0, 0, False
        t0 = self.clock()
        try:
            for attempt in range(self.max_attempts):
                last = attempt == self.max_attempts - 1
                if attempt:
                    retries += 1
                self._gate(breaker)
                sent = True
                try:
                    with http.stream("GET", url) as response:
                        status = response.status_code
                        if status == 429:
                            wait = _retry_after(response)
                            if last or wait > self.retry_after_cap:
                                raise TmdbBusy("TMDB asked us to slow down.", status)
                            self._pause(wait, t0, TmdbBusy, "TMDB asked us to slow down.")
                            continue
                        if status >= 500:
                            self._failure(breaker)
                            if last:
                                raise TmdbUnavailable(f"TMDB error {status}", status)
                            self._pause(
                                self._backoff(attempt),
                                t0,
                                TmdbUnavailable,
                                f"TMDB error {status}",
                            )
                            continue
                        self._success(breaker)
                        if status == 404:
                            raise TmdbNotFound("Not found on TMDB", status)
                        if status >= 400:
                            raise TmdbError(f"TMDB rejected the request ({status})", status)
                        content_length = response.headers.get("Content-Length")
                        if (
                            content_length
                            and content_length.isdigit()
                            and int(content_length) > cap
                        ):
                            raise TmdbInvalidImage(f"Image exceeds {cap} bytes ({content_length}).")
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in response.iter_bytes():
                            total += len(chunk)
                            if total > cap:
                                size = total
                                raise TmdbInvalidImage(f"Image exceeds {cap} bytes.")
                            chunks.append(chunk)
                        size = total
                        return b"".join(chunks)
                except httpx.RequestError as e:
                    status = 0
                    self._failure(breaker)
                    if last:
                        raise TmdbUnavailable(f"TMDB unreachable: {e}") from e
                    self._pause(
                        self._backoff(attempt), t0, TmdbUnavailable, f"TMDB unreachable: {e}"
                    )
                    continue
            raise TmdbUnavailable("TMDB retries exhausted")  # pragma: no cover
        finally:
            if sent:
                _record(label, status, started, size, retries, self.source)

    def _request(
        self,
        label: str,
        url: str,
        params: dict[str, Any] | None,
        breaker: CircuitBreaker,
        http: httpx.Client | None = None,
    ) -> httpx.Response:
        http = http or self.http
        started = time.perf_counter()
        status, size, retries, sent = 0, 0, 0, False
        t0 = self.clock()
        try:
            for attempt in range(self.max_attempts):
                last = attempt == self.max_attempts - 1
                if attempt:
                    retries += 1
                self._gate(breaker)
                sent = True
                try:
                    response = _get_capped(http, url, params)
                except TmdbError as e:
                    status = e.status or 0
                    raise
                except httpx.RequestError as e:  # timeouts, connection and decoding errors
                    status = 0
                    self._failure(breaker)
                    if last:
                        raise TmdbUnavailable(f"TMDB unreachable: {e}") from e
                    self._pause(
                        self._backoff(attempt), t0, TmdbUnavailable, f"TMDB unreachable: {e}"
                    )
                    continue
                status, size = response.status_code, len(response.content)
                if status == 429:
                    wait = _retry_after(response)
                    if last or wait > self.retry_after_cap:
                        raise TmdbBusy("TMDB asked us to slow down.", status)
                    self._pause(wait, t0, TmdbBusy, "TMDB asked us to slow down.")
                    continue
                if status >= 500:
                    self._failure(breaker)
                    if last:
                        raise TmdbUnavailable(f"TMDB error {status}", status)
                    self._pause(self._backoff(attempt), t0, TmdbUnavailable, f"TMDB error {status}")
                    continue
                self._success(breaker)
                if status == 404:
                    raise TmdbNotFound("Not found on TMDB", status)
                if status >= 400:
                    raise TmdbError(f"TMDB rejected the request ({status})", status)
                return response
            raise TmdbUnavailable("TMDB retries exhausted")  # pragma: no cover
        finally:
            if sent:
                _record(label, status, started, size, retries, self.source)


def _get_capped(http: httpx.Client, url: str, params: dict[str, Any] | None) -> httpx.Response:
    """GET with the body read in chunks and refused past MAX_API_BYTES (no retry)."""
    with http.stream("GET", url, params=params) as streamed:
        declared = streamed.headers.get("Content-Length", "")
        if declared.isdigit() and int(declared) > MAX_API_BYTES:
            raise TmdbError("TMDB response too large", streamed.status_code)
        body = bytearray()
        for chunk in streamed.iter_bytes():
            body += chunk
            if len(body) > MAX_API_BYTES:
                raise TmdbError("TMDB response too large", streamed.status_code)
    # The body is already decoded: drop the headers that describe the encoded form.
    headers = {
        k: v
        for k, v in streamed.headers.items()
        if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
    }
    return httpx.Response(
        streamed.status_code, headers=headers, content=bytes(body), request=streamed.request
    )


def _record(
    label: str, status: int, started: float, size: int, retries: int, source: str = ""
) -> None:
    TmdbCall.objects.create(
        endpoint=label,
        source=source[:40],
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


def _new_http(token: str, timeout: float, transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(
        transport=transport,
        timeout=timeout,
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )


def _new_image_http(timeout: float, transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=timeout, headers={"User-Agent": USER_AGENT})


_pools: dict[tuple[str, str, bool], httpx.Client] = {}
_pools_lock = threading.Lock()


def _shared(
    kind: str, token: str, interactive: bool, factory: Callable[[], httpx.Client]
) -> httpx.Client:
    """One connection pool per process and kind of client (httpx.Client is thread-safe)."""
    with _pools_lock:
        key = (kind, token, interactive)
        if key not in _pools:
            _pools[key] = factory()
        return _pools[key]


def get_client(*, interactive: bool, source: str = "") -> TmdbClient:
    options = client_options(interactive=interactive)
    token, timeout = settings.TMDB_READ_TOKEN, options["timeout"]
    http = _shared("api", token, interactive, lambda: _new_http(token, timeout, None))
    image_http = _shared("image", "", interactive, lambda: _new_image_http(timeout, None))
    return TmdbClient(token, http=http, image_http=image_http, source=source, **options)
