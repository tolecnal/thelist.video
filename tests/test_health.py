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
