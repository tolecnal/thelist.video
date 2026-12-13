from datetime import date
from pathlib import Path

import httpx
import pytest
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from tests.catalog.conftest import movie_payload
from thelist.catalog import tmdb
from thelist.catalog.budget import CircuitBreaker, TokenBucket
from thelist.catalog.models import TmdbCall
from thelist.catalog.tmdb import (
    TmdbBusy,
    TmdbError,
    TmdbNotFound,
    TmdbUnavailable,
    client_options,
)

pytestmark = pytest.mark.django_db


def test_sends_bearer_and_user_agent(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    tmdb_mock.client().movie(603)
    req = tmdb_mock.requests[0]
    assert req.headers["Authorization"] == "Bearer test-token"
    assert req.headers["User-Agent"].startswith("thelist.video/")
    assert "+https://thelist.video/about/" in req.headers["User-Agent"]


def test_search_sends_include_adult_false(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/search/movie", json={"results": [], "page": 1})
    tmdb_mock.client().search_movies("alien", page=2)
    params = tmdb_mock.requests[0].url.params
    assert params["include_adult"] == "false"
    assert params["query"] == "alien"
    assert params["page"] == "2"


def test_movie_uses_single_request_with_append(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    data = tmdb_mock.client().movie(603)
    assert data["id"] == 603
    assert len(tmdb_mock.requests) == 1
    params = tmdb_mock.requests[0].url.params
    assert params["append_to_response"] == (
        "images,release_dates,external_ids,credits,watch/providers"
    )
    assert params["include_image_language"] == "en,null"


def test_records_call(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    tmdb_mock.client().movie(603)
    call = TmdbCall.objects.get()
    assert call.endpoint == "/3/movie/{id}"
    assert call.status == 200
    assert call.bytes > 0
    assert call.retries == 0


def test_429_honours_retry_after(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=429, json={}, headers={"Retry-After": "2"})
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    tmdb_mock.client().movie(603)
    assert 2 in tmdb_mock.sleeps
    call = TmdbCall.objects.get()
    assert (call.status, call.retries) == (200, 1)


def test_retry_after_over_cap_raises_busy(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=429, json={}, headers={"Retry-After": "30"})
    with pytest.raises(TmdbBusy):
        tmdb_mock.client(**client_options(interactive=True)).movie(603)
    assert tmdb_mock.sleeps == []
    assert TmdbCall.objects.get().status == 429


def test_5xx_backs_off_with_jitter_then_gives_up(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=503, json={})
    with pytest.raises(TmdbUnavailable):
        tmdb_mock.client().movie(603)
    assert len(tmdb_mock.requests) == 3
    assert len(tmdb_mock.sleeps) == 2
    assert tmdb_mock.sleeps[1] > tmdb_mock.sleeps[0] > 0
    assert TmdbCall.objects.get().retries == 2


def test_5xx_then_success(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=502, json={})
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    assert tmdb_mock.client().movie(603)["id"] == 603


def test_timeout_counts_as_failure(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", raises=httpx.ReadTimeout("slow"))
    with pytest.raises(TmdbUnavailable):
        tmdb_mock.client().movie(603)
    assert TmdbCall.objects.get().status == 0


def test_404_raises_not_found_without_retry(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/1", status=404, json={"status_code": 34})
    with pytest.raises(TmdbNotFound):
        tmdb_mock.client().movie(1)
    assert len(tmdb_mock.requests) == 1


def test_other_4xx_raises_tmdb_error(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/1", status=401, json={})
    with pytest.raises(TmdbError) as exc:
        tmdb_mock.client().movie(1)
    assert not isinstance(exc.value, TmdbNotFound | TmdbBusy | TmdbUnavailable)


def test_open_breaker_short_circuits(tmdb_mock) -> None:
    breaker = CircuitBreaker(tmdb_mock._name, threshold=5)
    tmdb_mock.add("GET", "/3/movie/603", status=503, json={})
    client = tmdb_mock.client(breaker=breaker)
    with pytest.raises(TmdbUnavailable):
        client.movie(603)  # 3 failures
    with pytest.raises(TmdbUnavailable):
        client.movie(603)  # 3 more: breaker opens at 5
    sent = len(tmdb_mock.requests)
    with pytest.raises(TmdbUnavailable):
        client.movie(603)
    assert len(tmdb_mock.requests) == sent


def test_changes_window_over_14_days_rejected(tmdb_mock) -> None:
    with pytest.raises(ValueError):
        tmdb_mock.client().changed_movie_ids(date(2026, 1, 1), date(2026, 1, 16))


def test_changes_pages_through_results(tmdb_mock) -> None:
    tmdb_mock.add(
        "GET",
        "/3/movie/changes",
        callback=lambda r: httpx.Response(
            200,
            json={
                "page": int(r.url.params["page"]),
                "total_pages": 2,
                "results": [{"id": int(r.url.params["page"]) * 10, "adult": False}],
            },
        ),
    )
    ids = tmdb_mock.client().changed_movie_ids(date(2026, 1, 1), date(2026, 1, 15))
    assert ids == {10, 20}
    assert tmdb_mock.requests[0].url.params["start_date"] == "2026-01-01"
    assert tmdb_mock.requests[0].url.params["end_date"] == "2026-01-15"


def test_image_fetches_original(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=b"jpegbytes")
    assert tmdb_mock.client().image("/p1.jpg") == b"jpegbytes"
    assert tmdb_mock.requests[0].url.host == "image.tmdb.org"
    assert TmdbCall.objects.get().endpoint == "image"


def test_budget_unavailable_raises_busy(tmdb_mock) -> None:
    dead = redis.Redis(
        host="127.0.0.1", port=1, socket_connect_timeout=0.2, retry=Retry(NoBackoff(), 0)
    )
    client = tmdb_mock.client(
        bucket=TokenBucket("x", client=dead, rate=5), breaker=CircuitBreaker("x", client=dead)
    )
    with pytest.raises(TmdbBusy):
        client.movie(603)
    assert tmdb_mock.requests == []
    assert not TmdbCall.objects.exists()


def test_no_other_module_imports_httpx() -> None:
    """Each outside API has one client module: TMDB, MDBList, and barcode lookups."""
    root = Path(__file__).resolve().parents[2] / "src" / "thelist"
    allowed = {"catalog/tmdb.py", "catalog/mdblist.py", "catalog/barcodes.py"}
    offenders = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if ("import httpx" in p.read_text() or "from httpx" in p.read_text())
        and p.relative_to(root).as_posix() not in allowed
    ]
    assert offenders == []


def test_interactive_call_has_overall_deadline(tmdb_mock) -> None:
    clock = {"t": 0.0}

    def slow_503(request: httpx.Request) -> httpx.Response:
        clock["t"] += 5.5  # TMDB answers slowly, then fails
        return httpx.Response(503, json={})

    tmdb_mock.add("GET", "/3/movie/603", callback=slow_503)
    client = tmdb_mock.client(**client_options(interactive=True), clock=lambda: clock["t"])
    with pytest.raises(TmdbUnavailable):
        client.movie(603)
    assert len(tmdb_mock.requests) == 1  # a retry would overrun the deadline
    assert tmdb_mock.sleeps == []


def test_interactive_attempts_capped_at_two(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=503, json={})
    with pytest.raises(TmdbUnavailable):
        tmdb_mock.client(**client_options(interactive=True)).movie(603)
    assert len(tmdb_mock.requests) == 2


def test_non_json_200_is_a_tmdb_failure(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", content=b"<html>CDN error</html>")
    with pytest.raises(TmdbUnavailable):
        tmdb_mock.client().movie(603)


def test_undecodable_body_is_a_tmdb_failure(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", raises=httpx.DecodingError("bad gzip"))
    with pytest.raises(TmdbUnavailable):
        tmdb_mock.client().movie(603)


def test_get_client_reuses_connection_pool(settings) -> None:
    settings.TMDB_READ_TOKEN = "token-a"
    web = tmdb.get_client(interactive=True)
    assert web.http is tmdb.get_client(interactive=True).http
    assert web.http is not tmdb.get_client(interactive=False).http
    settings.TMDB_READ_TOKEN = "token-b"
    assert tmdb.get_client(interactive=True).http is not web.http


def _breakers(tmdb_mock):  # type: ignore[no-untyped-def]
    api = CircuitBreaker(tmdb_mock._name + "-api", threshold=5)
    images = CircuitBreaker(tmdb_mock._name + "-img", threshold=5)
    return api, images


def test_image_failures_do_not_pause_api(tmdb_mock) -> None:
    api, images = _breakers(tmdb_mock)
    client = tmdb_mock.client(breaker=api, image_breaker=images)
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", status=503, content=b"")
    tmdb_mock.add("GET", "/3/movie/603", json={"id": 603})
    for _ in range(2):
        with pytest.raises(TmdbUnavailable):
            client.image("/p1.jpg")  # 3 failures each: the image breaker opens
    sent = len(tmdb_mock.requests)
    with pytest.raises(TmdbUnavailable):
        client.image("/p1.jpg")
    assert len(tmdb_mock.requests) == sent  # image breaker open
    assert client.movie(603) == {"id": 603}


def test_api_failures_do_not_pause_images(tmdb_mock) -> None:
    api, images = _breakers(tmdb_mock)
    client = tmdb_mock.client(breaker=api, image_breaker=images)
    tmdb_mock.add("GET", "/3/movie/603", status=503, json={})
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=b"jpegbytes")
    for _ in range(2):
        with pytest.raises(TmdbUnavailable):
            client.movie(603)
    with pytest.raises(TmdbUnavailable):
        client.movie(603)  # API breaker open
    assert client.image("/p1.jpg") == b"jpegbytes"


def test_image_requests_carry_no_token(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/t/p/original/x.jpg", content=b"img")
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    client = tmdb_mock.client()
    client.image("/x.jpg")
    client.movie(603)
    image_req, api_req = tmdb_mock.requests
    assert "Authorization" not in image_req.headers
    assert image_req.headers.get("Accept") != "application/json"
    assert image_req.headers["User-Agent"].startswith("thelist.video/")
    assert api_req.headers["Authorization"] == "Bearer test-token"


def test_get_client_shares_one_image_pool(settings) -> None:
    settings.TMDB_READ_TOKEN = "t"
    a = tmdb.get_client(interactive=False)
    b = tmdb.get_client(interactive=False)
    assert a.image_http is b.image_http
    assert a.image_http is not a.http


@pytest.mark.parametrize(
    "bad_path",
    [
        "/../../secret.jpg",
        "/foo/bar.jpg",
        "/poster.svg",
        "https://evil.example/x.jpg",
        "/poster.jpg?x=1",
    ],
)
def test_image_rejects_unsafe_paths(tmdb_mock, bad_path) -> None:
    with pytest.raises(tmdb.TmdbInvalidImage):
        tmdb_mock.client().image(bad_path)
    assert tmdb_mock.requests == []


def test_image_rejects_oversized_response(tmdb_mock, monkeypatch) -> None:
    monkeypatch.setattr(tmdb, "MAX_IMAGE_BYTES", 1024)
    tmdb_mock.add(
        "GET",
        "/t/p/original/big.jpg",
        callback=lambda r: httpx.Response(200, content=b"x" * 2048),
    )
    with pytest.raises(tmdb.TmdbInvalidImage):
        tmdb_mock.client().image("/big.jpg")
