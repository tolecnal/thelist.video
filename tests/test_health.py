import time

import pytest


def test_healthz(client) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.django_db
def test_readyz_ok(client) -> None:
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok", "cache": "ok"}


def test_readyz_db_down(client, monkeypatch) -> None:
    monkeypatch.setattr("thelist.core.views._check_db", lambda: False)
    monkeypatch.setattr("thelist.core.views._check_cache", lambda: True)
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "error", "db": "error", "cache": "ok"}


@pytest.mark.django_db
def test_readyz_cache_down_is_fast(client, settings) -> None:
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": "redis://10.255.255.1:6379/0",
            "OPTIONS": {"socket_connect_timeout": 1, "socket_timeout": 1},
        }
    }
    start = time.monotonic()
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["cache"] == "error"
    assert time.monotonic() - start < 2.5


def test_readyz_db_unreachable_returns_503_fast() -> None:
    """Real unreachable Postgres (blackholed IP), not a mock: must not hang."""
    from tests.conftest import load_settings

    code = (
        "import time, django; django.setup(); from django.test import Client; "
        "t = time.monotonic(); r = Client().get('/readyz'); "
        "print(r.status_code, r.json()['db'], round(time.monotonic() - t, 2))"
    )
    r = load_settings(
        {
            "DJANGO_DEBUG": "1",
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": "postgres://u:p@10.255.255.1:5432/db",
            "CACHE_URL": "redis://localhost:6379/0",
            "ALLOWED_HOSTS": "testserver",
        },
        code=code,
    )
    assert r.returncode == 0, r.stderr[-2000:]
    status, db, elapsed = r.stdout.split()
    assert (status, db) == ("503", "error")
    assert float(elapsed) < 2.5


def test_health_endpoints_are_no_store(client, monkeypatch) -> None:
    monkeypatch.setattr("thelist.core.views._check_db", lambda: True)
    monkeypatch.setattr("thelist.core.views._check_cache", lambda: True)
    for path in ("/healthz", "/readyz"):
        r = client.get(path)
        assert "no-store" in r.get("Cache-Control", ""), path


def test_allauth_429_uses_styled_no_store_handler(rf) -> None:
    from allauth.core.internal.ratelimit import respond_429

    req = rf.get("/accounts/login/")
    r = respond_429(req)
    assert r.status_code == 429
    assert "no-store" in r.get("Cache-Control", "")
    assert "Too many requests" in r.content.decode()


@pytest.mark.django_db
def test_authenticated_pages_and_fragments_set_private_and_no_store(
    client, make_user, make_list, make_movie
) -> None:  # type: ignore[no-untyped-def]
    user = make_user("cache@example.com")
    movie = make_movie(603, "The Matrix")
    client.force_login(user)

    from django.urls import reverse

    for path in ("/about/", "/privacy/", "/terms/", reverse("lists:browse")):
        r = client.get(path)
        assert r.status_code == 200 and "private" in r.get("Cache-Control", ""), path

    # Own empty profile is not public: private, no-store, noindex.
    r_empty = client.get(f"/p/{user.pk}/")
    assert r_empty.status_code == 200
    assert "no-store" in r_empty.get("Cache-Control", "")
    assert r_empty.get("X-Robots-Tag") == "noindex, nofollow"

    # Authenticated movie_detail shows personal watch history and private list menu: no-store.
    r_movie = client.get(movie.get_absolute_url())
    assert "private" in r_movie.get("Cache-Control", "")
    assert "no-store" in r_movie.get("Cache-Control", "")

    # Search shares one URL for full page and htmx fragment.
    r_search = client.get("/movies/search/")
    vary = r_search.get("Vary", "")
    assert "HX-Request" in vary and "HX-History-Restore-Request" in vary
    assert "no-store" in r_search.get("Cache-Control", "")

    # Pending poster/thumb fragments must not be cached.
    r_poster = client.get(f"/movies/posters/{movie.default_poster_id}/?w=64&n=1")
    assert "no-store" in r_poster.get("Cache-Control", "")
    r_thumb = client.get("/movies/thumbs/999/?w=64&n=1")
    assert "no-store" in r_thumb.get("Cache-Control", "")

    # Public list varies on HX-Target and HX-Trigger as well as HX-Request.
    lst = make_list(user, "Public", movies=[movie])
    r_list = client.get(lst.get_absolute_url())
    list_vary = r_list.get("Vary", "")
    assert "HX-Target" in list_vary and "HX-Trigger" in list_vary

    # Editor GET endpoints must not be cached.
    from thelist.lists.models import ListImport

    job = ListImport.objects.create(list=lst, user=user, status=ListImport.Status.QUEUED)
    item = lst.items.first()
    for path in (
        f"/lists/{lst.short_id}/import/{job.pk}/",
        f"/lists/{lst.short_id}/search/",
        f"/lists/{lst.short_id}/items/{item.pk}/posters/",
    ):
        r_ed = client.get(path, headers={"HX-Request": "true"})
        assert "no-store" in r_ed.get("Cache-Control", ""), path
