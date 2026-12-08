from pathlib import Path

from tests.conftest import PROD_DB, load_settings


def test_missing_secret_key_in_production_fails() -> None:
    r = load_settings({"DATABASE_URL": PROD_DB})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "SECRET_KEY" in r.stderr


def test_missing_database_url_fails() -> None:
    r = load_settings({"SECRET_KEY": "x" * 50})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "DATABASE_URL" in r.stderr


def test_secret_file_is_read(tmp_path) -> None:
    f = tmp_path / "sk"
    f.write_text("s" * 50 + "\n")
    r = load_settings(
        {"SECRET_KEY_FILE": str(f), "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "x"},
        code="import django; django.setup(); from django.conf import settings; "
        "print(settings.SECRET_KEY)",
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "s" * 50


def test_production_security_flags(settings_prod) -> None:
    assert settings_prod["DEBUG"] is False
    assert settings_prod["SECURE_PROXY_SSL_HEADER"] == ("HTTP_X_FORWARDED_PROTO", "https")
    assert settings_prod["SECURE_SSL_REDIRECT"] is True
    assert settings_prod["SESSION_COOKIE_SECURE"] is True
    assert settings_prod["CSRF_COOKIE_SECURE"] is True
    assert settings_prod["SECURE_HSTS_SECONDS"] == 31536000


def test_forwarded_https_not_redirected(client, settings) -> None:
    settings.SECURE_SSL_REDIRECT = True
    r = client.get("/healthz", HTTP_X_FORWARDED_PROTO="https")
    assert r.status_code == 200


def test_static_root_from_env() -> None:
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "STATIC_ROOT": "/app/staticfiles",
        },
        code="import django; django.setup(); from django.conf import settings; "
        "print(settings.STATIC_ROOT)",
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "/app/staticfiles"


def test_database_uses_pool_not_persistent_connections(settings) -> None:
    db = settings.DATABASES["default"]
    assert db["CONN_MAX_AGE"] == 0
    assert db["OPTIONS"]["pool"]["timeout"] <= 1.5
    assert db["OPTIONS"]["connect_timeout"] == 2


def test_loopback_hosts_always_allowed_for_container_healthcheck() -> None:
    code = (
        "import django; django.setup(); from django.conf import settings; "
        "print(','.join(settings.ALLOWED_HOSTS))"
    )
    r = load_settings(
        {"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "thelist.video"},
        code=code,
    )
    assert r.returncode == 0, r.stderr
    hosts = r.stdout.strip().split(",")
    assert {"thelist.video", "127.0.0.1", "localhost"} <= set(hosts)


def test_empty_allowed_hosts_in_production_fails() -> None:
    r = load_settings({"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "ALLOWED_HOSTS" in r.stderr


def _hsts_preload(extra: dict[str, str]) -> bool:
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "print(s.SECURE_HSTS_PRELOAD)"
    )
    env = {"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "thelist.video"}
    r = load_settings({**env, **extra}, code=code)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip() == "True"


def test_hsts_preload_is_opt_in() -> None:
    # The preload list is hard to leave and covers every subdomain: the operator decides.
    assert _hsts_preload({}) is False
    assert _hsts_preload({"HSTS_PRELOAD": "1"}) is True
    caddy = (Path(__file__).resolve().parents[1] / "docker" / "Caddyfile").read_text()
    assert "preload" not in caddy
