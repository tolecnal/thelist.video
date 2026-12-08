"""MDBList API client (ratings and parental guide), used only by the worker.

MDBList takes the API key as the ``apikey`` query parameter, so request URLs carry it.
They must never reach a log or an error message: the ``httpx`` loggers are kept at
WARNING (settings.LOGGING), errors are rebuilt without the original exception (whose
message includes the URL), and Sentry events are scrubbed (core.errors.scrub).
"""

import contextlib
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
from django.conf import settings
from django.core.cache import cache

from thelist.catalog.tmdb import USER_AGENT
from thelist.core.site_settings import get_setting

BASE_URL = "https://api.mdblist.com"
MAX_BATCH = 200
TIMEOUT = 10.0
MAX_API_BYTES = 4 * 1024 * 1024


class MdblistError(Exception):
    pass


class MdblistRateLimited(MdblistError):
    """MDBList answered 429: wait ``retry_after`` seconds."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"MDBList rate limit; retry after {retry_after}s")
        self.retry_after = retry_after


class MdblistUnavailable(MdblistError):
    """MDBList failed (5xx, unexpected status, bad JSON) or could not be reached."""


class MdblistBudgetExhausted(MdblistError):
    """Today's share of the daily request budget is used up (or can't be checked)."""


def enabled() -> bool:
    return bool(settings.MDBLIST_API_KEY)


COOLDOWN_KEY = "mdblist:cooldown"


def cooldown_until() -> datetime | None:
    """UTC timestamp until which sync should pause (after a 429 or hitting KEY_RESERVE)."""
    try:
        raw = cache.get(COOLDOWN_KEY)
    except Exception:
        return None
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def set_cooldown(until: datetime, *, now: datetime) -> None:
    ttl = max(1, int((until - now).total_seconds()))
    with contextlib.suppress(Exception):
        cache.set(COOLDOWN_KEY, until.astimezone(UTC).isoformat(), ttl)


def _budget_key() -> str:
    return f"mdblist:used:{datetime.now(UTC).date().isoformat()}"


def _drop_old_budgets(today: str) -> None:
    client = cache._cache.get_client(write=True)  # type: ignore[attr-defined]
    keep = cache.make_key(today)
    old = [
        k
        for k in client.scan_iter(match=cache.make_key("mdblist:used:*"))
        if (k.decode() if isinstance(k, bytes) else k) != keep
    ]
    if old:
        client.delete(*old)


def take_budget() -> None:
    """Count one request against ``mdblist.daily_budget`` (days in UTC, like MDBList's).

    Fails closed: if Valkey can't be reached, no request is made.
    """
    limit = int(get_setting("mdblist.daily_budget"))
    key = _budget_key()
    try:
        # No expiry: Valkey evicts only keys with one (volatile-lru), so the count can't
        # be dropped to make room. Earlier days are removed when a new day starts.
        if cache.add(key, 0, None):
            _drop_old_budgets(key)
        used = int(cache.incr(key))
    except Exception:
        raise MdblistBudgetExhausted("MDBList budget unavailable") from None
    if used > limit:
        raise MdblistBudgetExhausted(f"MDBList daily budget of {limit} used")


class MdblistClient:
    def __init__(self, api_key: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self._key = api_key
        # The key's remaining requests in MDBList's current window, from the last answer.
        # Other tools may share the key, so this can be lower than our own count says.
        self.remaining: int | None = None
        self._http = httpx.Client(
            base_url=BASE_URL,
            transport=transport,
            timeout=TIMEOUT,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def __repr__(self) -> str:
        return "MdblistClient()"

    def movie(self, tmdb_id: int) -> dict[str, Any] | None:
        """One movie with ratings and parental guide; None if MDBList doesn't know it."""
        data = self._call(
            "GET",
            f"/tmdb/movie/{int(tmdb_id)}/",
            params={"append_to_response": "parental"},
            missing_ok=True,
        )
        if data is None:
            return None
        if not isinstance(data, dict) or "error" in data or data.get("response") is False:
            raise MdblistUnavailable("MDBList sent an unexpected movie answer")
        return data

    def movies(self, tmdb_ids: Sequence[int]) -> list[dict[str, Any]]:
        """Ratings for up to MAX_BATCH movies (no parental guide); unknown ids are left out."""
        if len(tmdb_ids) > MAX_BATCH:
            raise ValueError(f"At most {MAX_BATCH} ids per MDBList batch.")
        data = self._call("POST", "/tmdb/movie/", json={"ids": [int(i) for i in tmdb_ids]})
        if not isinstance(data, list):  # an error object: not "none of these are known"
            raise MdblistUnavailable("MDBList sent an unexpected batch answer")
        return [d for d in data if isinstance(d, dict)]

    def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: Any = None,
        missing_ok: bool = False,
    ) -> Any:
        failure = ""
        too_large = False
        status = 0
        remaining = ""
        retry_after = 60
        raw_body = bytearray()
        try:
            with self._http.stream(
                method, path, params={**(params or {}), "apikey": self._key}, json=json
            ) as response:
                status = response.status_code
                remaining = response.headers.get("X-RateLimit-Remaining", "")
                retry_after = _retry_after(response)
                declared = response.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > MAX_API_BYTES:
                    too_large = True
                elif status == 200:
                    for chunk in response.iter_bytes():
                        raw_body += chunk
                        if len(raw_body) > MAX_API_BYTES:
                            too_large = True
                            break
        except httpx.HTTPError as e:
            failure = type(e).__name__
        if failure:  # raised outside the except block: no chained exception with the URL
            raise MdblistUnavailable(f"MDBList unreachable ({failure})")
        if remaining.isdigit():
            self.remaining = int(remaining)
        if status == 429:
            raise MdblistRateLimited(retry_after)
        if status == 404 and missing_ok:
            return None
        if status != 200:
            raise MdblistUnavailable(f"MDBList answered {status}")
        if too_large:
            raise MdblistUnavailable("MDBList response too large")
        try:
            return httpx.Response(200, content=bytes(raw_body)).json()
        except ValueError:
            pass
        raise MdblistUnavailable("MDBList sent invalid JSON")


def _retry_after(response: httpx.Response) -> int:
    raw = response.headers.get("Retry-After", "")
    return int(raw) if raw.isdigit() else 60


_client: MdblistClient | None = None
_client_key = ""
_lock = threading.Lock()


def get_client() -> MdblistClient:
    """The process's client for the configured key (created on first use)."""
    global _client, _client_key
    with _lock:
        if _client is None or _client_key != settings.MDBLIST_API_KEY:
            _client = MdblistClient(settings.MDBLIST_API_KEY)
            _client_key = settings.MDBLIST_API_KEY
        return _client
