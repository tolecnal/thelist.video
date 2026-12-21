"""TMDB test double: an httpx.MockTransport router plus a client wired to it."""

import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from thelist.catalog import tmdb
from thelist.catalog.budget import CircuitBreaker, TokenBucket

Responder = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


class TmdbMock:
    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], list[Responder]] = {}
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self._name = f"test-{uuid.uuid4().hex}"

    def add(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        status: int = 200,
        headers: dict[str, str] | None = None,
        content: bytes | None = None,
        raises: Exception | None = None,
        callback: Callable[[httpx.Request], httpx.Response] | None = None,
    ) -> None:
        """Queue a response for METHOD PATH; the last queued one repeats."""
        if raises is not None:
            responder: Responder = raises
        elif callback is not None:
            responder = callback
        elif content is not None:
            responder = httpx.Response(status, content=content, headers=headers)
        else:
            responder = httpx.Response(status, json=json, headers=headers)
        self.routes.setdefault((method, path), []).append(responder)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.routes.get((request.method, request.url.path))
        if not queue:
            return httpx.Response(599, json={"error": f"unmocked {request.url.path}"})
        responder = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(responder, Exception):
            raise responder
        if callable(responder) and not isinstance(responder, httpx.Response):
            return responder(request)
        return responder

    def client(self, **kwargs: Any) -> tmdb.TmdbClient:
        kwargs.setdefault("bucket", TokenBucket(self._name, rate=1000))
        kwargs.setdefault("breaker", CircuitBreaker(self._name))
        kwargs.setdefault("image_breaker", CircuitBreaker(self._name + "-img"))
        kwargs.setdefault("sleep", self.sleeps.append)
        return tmdb.TmdbClient("test-token", transport=httpx.MockTransport(self.handler), **kwargs)


@pytest.fixture
def tmdb_mock(monkeypatch: pytest.MonkeyPatch) -> TmdbMock:
    mock = TmdbMock()

    def _get_client(*, interactive: bool, source: str = "") -> tmdb.TmdbClient:
        return mock.client(source=source, **tmdb.client_options(interactive=interactive))

    monkeypatch.setattr(tmdb, "get_client", _get_client)
    return mock


def movie_payload(tmdb_id: int = 603, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": tmdb_id,
        "title": "The Matrix",
        "original_title": "The Matrix",
        "release_date": "1999-03-30",
        "overview": "A hacker learns the truth.",
        "runtime": 136,
        "genres": [{"id": 28, "name": "Action"}, {"id": 878, "name": "Science Fiction"}],
        "tagline": "Welcome to the Real World.",
        "adult": False,
        "poster_path": "/p1.jpg",
        "external_ids": {"imdb_id": "tt0133093"},
        "release_dates": {"results": []},
        "images": {
            "posters": [
                {
                    "file_path": "/p1.jpg",
                    "iso_639_1": "en",
                    "width": 1000,
                    "height": 1500,
                    "vote_average": 5.5,
                },
                {
                    "file_path": "/p2.jpg",
                    "iso_639_1": None,
                    "width": 2000,
                    "height": 3000,
                    "vote_average": 5.1,
                },
            ]
        },
    }
    data.update(overrides)
    return data
