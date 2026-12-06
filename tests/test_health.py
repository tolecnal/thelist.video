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
