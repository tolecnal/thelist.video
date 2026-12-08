"""MDBList HTTP client: requests, errors, daily budget, and never leaking the API key."""

import json
import logging

import httpx
import pytest
from django.conf import settings as django_settings
from django.core.cache import cache

from thelist.catalog import mdblist
from thelist.core.errors import scrub
from thelist.core.models import SiteSetting

KEY = "k-secret"


def _client(handler) -> mdblist.MdblistClient:  # type: ignore[no-untyped-def]
    return mdblist.MdblistClient(KEY, transport=httpx.MockTransport(handler))


def test_movie_sends_key_and_parental() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"title": "The Matrix", "ratings": []})

    assert _client(handler).movie(603) == {"title": "The Matrix", "ratings": []}
    url = seen[0].url
    assert seen[0].method == "GET"
    assert url.host == "api.mdblist.com"
    assert url.path == "/tmdb/movie/603/"
    assert url.params["apikey"] == KEY
    assert url.params["append_to_response"] == "parental"


def test_movie_404_returns_none() -> None:
    assert _client(lambda r: httpx.Response(404, json={"error": "Not found."})).movie(1) is None


def test_movies_posts_ids_and_caps_at_200() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[{"ids": {"tmdb": 603}}])

    client = _client(handler)
    assert client.movies([603, 550]) == [{"ids": {"tmdb": 603}}]
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/tmdb/movie/"
    assert seen[0].url.params["apikey"] == KEY
    assert json.loads(seen[0].content) == {"ids": [603, 550]}
    with pytest.raises(ValueError):
        client.movies(list(range(1, 202)))


def test_429_raises_rate_limited_with_retry_after() -> None:
    client = _client(
        lambda r: httpx.Response(429, headers={"Retry-After": "120"}, json={"error": "x"})
    )
    with pytest.raises(mdblist.MdblistRateLimited) as info:
        client.movie(603)
    assert info.value.retry_after == 120


@pytest.mark.parametrize("failure", ["status", "network"])
def test_5xx_and_network_errors_raise_unavailable_without_key(failure: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "network":
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
        return httpx.Response(503, json={"error": "down"})

    with pytest.raises(mdblist.MdblistUnavailable) as info:
        _client(handler).movie(603)
    assert KEY not in str(info.value)
    assert KEY not in repr(info.value)
    assert info.value.__cause__ is None


def test_key_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        _client(lambda r: httpx.Response(200, json={})).movie(603)
        with pytest.raises(mdblist.MdblistUnavailable):
            _client(lambda r: httpx.Response(500)).movie(603)
    assert all(KEY not in r.getMessage() for r in caplog.records)
    loggers = django_settings.LOGGING["loggers"]
    assert loggers["httpx"]["level"] == "WARNING"
    assert loggers["httpcore"]["level"] == "WARNING"


def test_client_repr_hides_key() -> None:
    assert KEY not in repr(_client(lambda r: httpx.Response(200, json={})))


@pytest.mark.django_db
def test_take_budget_counts_per_day() -> None:
    cache.clear()
    SiteSetting.objects.update_or_create(key="mdblist.daily_budget", defaults={"value": "2"})
    mdblist.take_budget()
    mdblist.take_budget()
    with pytest.raises(mdblist.MdblistBudgetExhausted):
        mdblist.take_budget()


def test_take_budget_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ConnectionError("valkey down")

    monkeypatch.setattr(mdblist, "get_setting", lambda key: 800)
    monkeypatch.setattr(mdblist.cache, "incr", broken)
    monkeypatch.setattr(mdblist.cache, "add", broken)
    with pytest.raises(mdblist.MdblistBudgetExhausted):
        mdblist.take_budget()


def test_enabled_follows_setting(settings) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = ""
    assert mdblist.enabled() is False
    settings.MDBLIST_API_KEY = KEY
    assert mdblist.enabled() is True


def test_sentry_scrub_redacts_apikey() -> None:
    event = {
        "breadcrumbs": {
            "values": [
                {
                    "message": "GET https://api.mdblist.com/x?apikey=k-secret",
                    "data": {"url": "https://api.mdblist.com/x?apikey=k-secret&a=1"},
                }
            ]
        },
        "exception": {"values": [{"value": "failed: https://h/?apikey=k-secret"}]},
    }
    assert KEY not in json.dumps(scrub(event, {}))


def test_remaining_tracks_rate_limit_header() -> None:
    client = _client(
        lambda r: httpx.Response(200, json={}, headers={"X-RateLimit-Remaining": "41"})
    )
    assert client.remaining is None
    client.movie(603)
    assert client.remaining == 41


def test_movies_non_list_body_is_unavailable() -> None:
    client = _client(lambda r: httpx.Response(200, json={"error": "Invalid API key!"}))
    with pytest.raises(mdblist.MdblistUnavailable):
        client.movies([603])


@pytest.mark.parametrize(
    "payload",
    [
        {"error": "Invalid API key!"},
        {"response": False, "error": "Movie not found"},
        ["unexpected", "list"],
    ],
)
def test_movie_error_or_non_dict_200_is_unavailable(payload: object) -> None:
    client = _client(lambda r: httpx.Response(200, json=payload))
    with pytest.raises(mdblist.MdblistUnavailable):
        client.movie(603)


def test_mdblist_refuses_oversized_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mdblist, "MAX_API_BYTES", 64)
    client = _client(lambda r: httpx.Response(200, content=b'{"x":"' + b"a" * 200 + b'"}'))
    with pytest.raises(mdblist.MdblistUnavailable, match="too large"):
        client.movie(603)


def test_sentry_spans_are_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    import sentry_sdk

    from thelist.core import errors

    seen: dict[str, object] = {}
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: seen.update(kw))
    errors.init_sentry("https://k@sentry.invalid/1", "test", 0.1)
    redact = seen["before_send_span"]
    span = {
        "name": "GET https://api.mdblist.com/tmdb/movie/603/?apikey=k-secret",
        "attributes": {"url.full": "https://api.mdblist.com/x?apikey=k-secret", "n": 1},
    }
    assert KEY not in json.dumps(redact(span, {}))  # type: ignore[operator]
    assert KEY not in json.dumps(span)  # edited in place too
    assert span["attributes"]["n"] == 1
