from tests.conftest import PROD_DB, load_settings

CHECK = (
    "import django; django.setup(); import sentry_sdk; c = sentry_sdk.get_client(); "
    "dc = c.options.get('data_collection') or {}; "
    "print(c.is_active(), dc.get('user_info'), dc.get('cookies', {}).get('mode'), "
    "dc.get('http_bodies'), c.options.get('environment'))"
)
BASE = {"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "x"}


def test_sentry_off_without_dsn() -> None:
    r = load_settings(BASE, code=CHECK)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[0] == "False"


def test_sentry_on_with_dsn_and_no_pii() -> None:
    env = {
        **BASE,
        "SENTRY_DSN": "https://public@sentry.example.invalid/1",
        "SENTRY_ENVIRONMENT": "staging",
    }
    r = load_settings(env, code=CHECK)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["True", "False", "off", "[]", "staging"]


def test_scrub_removes_cookies_and_auth() -> None:
    from thelist.core.errors import scrub

    event = {
        "request": {
            "cookies": {"sessionid": "s"},
            "headers": {"Cookie": "sessionid=s", "Authorization": "Bearer t", "Accept": "*/*"},
        },
        "user": {"id": 7, "email": "a@example.com", "ip_address": "203.0.113.7"},
    }
    out = scrub(event, {})
    assert out is not None
    assert "cookies" not in out["request"]
    assert out["request"]["headers"] == {"Accept": "*/*"}
    assert out["user"] == {"id": 7}
