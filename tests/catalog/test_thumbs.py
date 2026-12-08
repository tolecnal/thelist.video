"""Search hits for movies we don't have yet show TMDB's small thumbnail, cached locally."""

import io
import os
import time

import pytest
from django.core.cache import cache
from django.core.files.storage import default_storage
from PIL import Image

from thelist.catalog import tasks
from thelist.catalog.images import thumb_name
from thelist.catalog.search import search_movies

pytestmark = pytest.mark.django_db

MATRIX = {
    "id": 603,
    "title": "The Matrix",
    "release_date": "1999-03-30",
    "adult": False,
    "poster_path": "/p1.jpg",
}
RESULTS = {"page": 1, "total_pages": 1, "results": [MATRIX]}


@pytest.fixture(autouse=True)
def _env(settings, tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings.MEDIA_ROOT = tmp_path
    cache.clear()


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (154, 231), (200, 30, 40)).save(buf, "JPEG")
    return buf.getvalue()


def _thumb_jobs(app) -> list[dict]:  # type: ignore[no-untyped-def]
    return [j for j in app.connector.jobs.values() if j["task_name"] == "catalog.fetch_thumb"]


def _write_thumb(tmdb_id: int) -> None:
    path = default_storage.path(thumb_name(tmdb_id))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"webp")


def test_search_rows_carry_poster_path(tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    assert search_movies("matrix")[0].poster_path == "/p1.jpg"


def test_unknown_hit_queues_thumb_once(client, user, tmdb_mock, procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(user)
    client.get("/movies/search/?q=matrix")
    client.get("/movies/search/?q=matrix")
    jobs = _thumb_jobs(procrastinate_app)
    assert len(jobs) == 1
    assert jobs[0]["args"] == {"tmdb_id": 603, "poster_path": "/p1.jpg"}


def test_thumb_path_only_from_cached_search(client, user, tmdb_mock, procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(user)
    client.get("/movies/search/?q=matrix&poster_path=/evil.jpg")
    client.get("/movies/thumbs/603/?poster_path=/evil.jpg&n=1")
    assert {j["args"]["poster_path"] for j in _thumb_jobs(procrastinate_app)} == {"/p1.jpg"}


def test_known_movie_pending_poster_polls_not_thumb(
    client, user, tmdb_mock, make_movie, procrastinate_app
) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603)
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(user)
    html = client.get("/movies/search/?q=matrix").content.decode()
    assert f"/movies/posters/{movie.default_poster_id}/" in html
    assert _thumb_jobs(procrastinate_app) == []


def test_thumb_rendered_when_file_exists(client, user, tmdb_mock, procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    _write_thumb(603)
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(user)
    html = client.get("/movies/search/?q=matrix").content.decode()
    assert '<img src="/media/thumbs/603.webp"' in html
    assert _thumb_jobs(procrastinate_app) == []


def test_pending_thumb_polls_then_stops(client, user, tmdb_mock, procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(user)
    html = client.get("/movies/search/?q=matrix").content.decode()
    assert 'hx-get="/movies/thumbs/603/?w=64&amp;n=1"' in html
    assert "hx-get" in client.get("/movies/thumbs/603/?w=64&n=9").content.decode()
    assert "hx-get" not in client.get("/movies/thumbs/603/?w=64&n=10").content.decode()
    _write_thumb(603)
    ready = client.get("/movies/thumbs/603/?w=64&n=2").content.decode()
    assert '<img src="/media/thumbs/603.webp"' in ready
    assert "hx-get" not in ready


def test_fetch_thumb_writes_webp_without_token(tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/t/p/w154/p1.jpg", content=_jpeg())
    tasks.fetch_thumb(tmdb_id=603, poster_path="/p1.jpg")
    with Image.open(default_storage.path(thumb_name(603))) as img:
        assert img.format == "WEBP"
        assert img.width == 154
    assert "Authorization" not in tmdb_mock.requests[0].headers


def test_fetch_thumb_refuses_odd_paths(tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tasks.fetch_thumb(tmdb_id=603, poster_path="/../../etc/passwd")
    assert tmdb_mock.requests == []
    assert not default_storage.exists(thumb_name(603))


def test_render_thumb_survives_very_wide_image() -> None:
    from thelist.catalog.images import render_thumb

    buf = io.BytesIO()
    Image.new("RGB", (1000, 2), (255, 0, 0)).save(buf, "PNG")
    out = render_thumb(buf.getvalue())
    with Image.open(io.BytesIO(out)) as img:
        assert img.width == 154 and img.height == 1


def test_thumbs_survives_valkey_outage(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog import thumbs

    def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ConnectionError("valkey down")

    monkeypatch.setattr(thumbs.cache, "get", _boom)
    monkeypatch.setattr(thumbs.cache, "set", _boom)
    thumbs.mark_thumb_failed(603)
    assert thumbs.thumb_failed(603) is False


def test_import_view_rejects_invalid_tmdb_ids(client, user, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    client.force_login(user)
    for bad in ("0", "-1", str(2**31), str(10**25)):
        assert client.post("/movies/import/", {"tmdb_id": bad}).status_code == 400
    assert tmdb_mock.requests == []


def test_prune_thumbs_removes_old_files() -> None:
    _write_thumb(1)
    _write_thumb(2)
    old = time.time() - 31 * 86400
    os.utime(default_storage.path(thumb_name(1)), (old, old))
    tasks.prune_thumbs(timestamp=0)
    assert not default_storage.exists(thumb_name(1))
    assert default_storage.exists(thumb_name(2))


def test_add_results_show_thumbs(client, make_user, make_list, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    owner = make_user("owner@example.com")
    lst = make_list(owner)
    _write_thumb(603)
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(owner)
    html = client.get(f"/lists/{lst.short_id}/search/?q=matrix").content.decode()
    assert '<img src="/media/thumbs/603.webp"' in html


def test_thumb_path_rejects_trailing_newline(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    calls = []
    monkeypatch.setattr(tasks.tmdb, "get_client", lambda **kw: calls.append(kw))
    tasks.fetch_thumb(tmdb_id=603, poster_path="/p1.jpg\n")
    assert calls == []


def test_failed_thumb_not_requeued(client, user, tmdb_mock, procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/t/p/w154/p1.jpg", status=404, content=b"")
    tasks.fetch_thumb(tmdb_id=603, poster_path="/p1.jpg")
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(user)
    html = client.get("/movies/search/?q=matrix").content.decode()
    assert _thumb_jobs(procrastinate_app) == []
    assert "/movies/thumbs/603/" not in html


def test_known_movie_failed_poster_gets_thumb(
    client, user, tmdb_mock, make_movie, procrastinate_app
) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog.models import Poster

    movie = make_movie(603)
    Poster.objects.filter(pk=movie.default_poster_id).update(status=Poster.Status.FAILED)
    tmdb_mock.add("GET", "/3/search/movie", json=RESULTS)
    client.force_login(user)
    html = client.get("/movies/search/?q=matrix").content.decode()
    assert len(_thumb_jobs(procrastinate_app)) == 1
    assert "/movies/thumbs/603/" in html


def test_thumb_poll_stops_once_failed(client) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog.thumbs import mark_thumb_failed

    mark_thumb_failed(603)
    assert "hx-get" not in client.get("/movies/thumbs/603/?w=64&n=1").content.decode()
