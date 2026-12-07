"""Security regression tests for hardening remediations (H-1..H-3, M-1..M-4, L-1..L-3)."""

import json
import pickle
import time
from pathlib import Path

import pytest
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from django.core.cache import cache
from django.test import Client

from tests.accounts.helpers import provider_login
from tests.catalog.conftest import movie_payload
from thelist.accounts import tasks as account_tasks
from thelist.accounts.admin import UserAdmin
from thelist.accounts.admin_access import is_admin_allowed
from thelist.accounts.models import DataExport, User
from thelist.catalog import importer
from thelist.core.cache import JsonRedisSerializer
from thelist.core.models import SiteSetting
from thelist.lists import moderation

pytestmark = pytest.mark.django_db


# ---- H-1: Safe JSON cache serializer (no pickle deserialization)


def test_cache_uses_json_serializer_not_pickle() -> None:
    serializer = cache._cache._serializer  # type: ignore[attr-defined]
    assert isinstance(serializer, JsonRedisSerializer)
    # Round-trip ints (atomic fast-path) and JSON structures.
    assert serializer.dumps(42) == 42
    assert serializer.loads(b"42") == 42
    encoded = serializer.dumps({"v": "30/m", "items": [1, True, None]})
    assert isinstance(encoded, bytes)
    assert serializer.loads(encoded) == {"v": "30/m", "items": [1, True, None]}
    # Pickle bytes are rejected instead of executed.
    pickled = pickle.dumps({"evil": 1})
    with pytest.raises((UnicodeDecodeError, json.JSONDecodeError)):
        serializer.loads(pickled)


# ---- H-3: Admin session MFA enforcement, strict types, absolute lifetime, suspension


def test_admin_requires_session_mfa_not_just_enrollment(
    client, make_user, passkey_for, settings
) -> None:
    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    passkey_for(admin)
    # Logged in without MFA in session (e.g. pre-MFA session): redirected to WebAuthn reauth.
    client.force_login(admin)
    r = client.get("/admin/")
    assert r.status_code == 302
    assert "/accounts/2fa/webauthn/reauthenticate/" in r["Location"]


def test_admin_rejects_stale_mfa_session(
    client, make_user, passkey_for, mfa_login, settings
) -> None:
    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    passkey_for(admin)
    mfa_login(client, admin, age_seconds=settings.ADMIN_SESSION_MAX_AGE + 60)
    r = client.get("/admin/")
    assert r.status_code == 302
    assert "/accounts/2fa/webauthn/reauthenticate/" in r["Location"]


def test_admin_orphaned_recovery_codes_do_not_grant_access(
    client, make_user, mfa_login, settings
) -> None:
    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    Authenticator.objects.create(
        user=admin,
        type=Authenticator.Type.RECOVERY_CODES,
        data={"seed": "enc", "used_mask": 0},
    )
    assert is_admin_allowed(admin) is False
    mfa_login(client, admin)
    assert client.get("/admin/").status_code == 404


def test_suspending_admin_clears_staff_flags_and_blocks_admin(
    make_user, passkey_for, settings
) -> None:
    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    passkey_for(admin)
    admin.is_staff = admin.is_superuser = True
    admin.save(update_fields=["is_staff", "is_superuser"])
    moderation.suspend_user(admin, "compromised")
    admin.refresh_from_db()
    assert not admin.is_staff and not admin.is_superuser
    assert is_admin_allowed(admin) is False


def test_session_absolute_max_age_logs_user_out(client, user, settings) -> None:
    client.force_login(user)
    session = client.session
    session["session_started_at"] = int(time.time()) - settings.SESSION_ABSOLUTE_MAX_AGE - 60
    session.save()
    client.get("/")
    assert "_auth_user_id" not in client.session


# ---- M-1: google_hint OAuth parameter injection prevention


@pytest.mark.parametrize(
    "poison",
    [
        "a&prompt=consent@example.com",
        "a=1&hd=evil.example@example.com",
        "me@example.com#frag",
        "me@example.com?extra=1",
    ],
)
def test_google_hint_rejects_query_injection_chars(client, settings, poison) -> None:
    settings.SOCIALACCOUNT_PROVIDERS = {"google": {"APP": {"client_id": "g", "secret": "s"}}}
    client.cookies["google_hint"] = poison
    html = client.get("/accounts/login/").content.decode()
    assert "auth_params=" not in html
    assert "prompt" not in html


# ---- M-2: GitHub does not silently auto-connect by email


def test_github_verified_email_does_not_auto_link_existing_user(user) -> None:
    provider_login("github", email=user.email, verified=True)
    assert not SocialAccount.objects.filter(user=user, provider="github").exists()


# ---- M-3: TMDB image path validation (client tests live in tests/catalog/test_tmdb.py)


def test_importer_ignores_unsafe_poster_paths(make_movie) -> None:
    payload = movie_payload(999, poster_path="/../../bad.jpg")
    payload["images"]["posters"] = [
        {"file_path": "/good_1.jpg", "iso_639_1": "en", "width": 500, "height": 750},
        {"file_path": "/../traversal.jpg", "iso_639_1": "en", "width": 500, "height": 750},
    ]
    from thelist.catalog.models import Movie

    m = Movie(tmdb_id=999)
    importer.apply_details(m, payload)
    assert list(m.posters.values_list("file_path", flat=True)) == ["/good_1.jpg"]
    assert m.default_poster is None


# ---- M-4: Trusted proxy default & Caddyfile HSTS on /media/*


def test_caddyfile_sets_hsts_and_referrer_on_media() -> None:
    caddy = (Path(__file__).resolve().parents[1] / "docker/Caddyfile").read_text()
    assert "Strict-Transport-Security" in caddy
    assert "Referrer-Policy" in caddy


# ---- L-1: Encrypted DataExport payload & rate limits


def test_data_export_payload_encrypted_at_rest(user) -> None:
    export = DataExport.objects.create(user=user)
    account_tasks.export_data(export_id=export.pk)
    export.refresh_from_db()
    assert isinstance(export.payload, dict)
    assert export.payload.get("v") == 1 and isinstance(export.payload.get("enc"), str)
    # Raw stored JSON must not leak the user's email in plaintext.
    assert user.email not in json.dumps(export.payload)
    # Decryption recovers the full bundle.
    assert export.decrypt_payload()["profile"]["email"] == user.email


def test_my_lists_and_export_status_are_rate_limited(user) -> None:
    cache.clear()
    SiteSetting.objects.update_or_create(key="ratelimit.poll", defaults={"value": "1/m"})
    c = Client()
    c.force_login(user)
    assert c.get("/accounts/export/status/").status_code == 200
    assert c.get("/accounts/export/status/").status_code == 204  # quiet poll limit
    assert c.get("/movies/603/my-lists/").status_code == 429


# ---- L-2: PolicyGateMiddleware permits GDPR export and account deletion


@pytest.mark.parametrize("path", ["/accounts/delete/", "/accounts/export/status/"])
def test_policy_gate_exempts_gdpr_export_and_delete(client, user, settings, path) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.get(path)
    assert not (r.status_code == 302 and r["Location"].startswith("/accounts/consent/"))


# ---- L-3: UserAdmin privilege flags readonly & OG branding


def test_user_admin_staff_flags_are_readonly() -> None:
    assert "is_staff" in UserAdmin.readonly_fields
    assert "is_superuser" in UserAdmin.readonly_fields
    assert issubclass(User, object)


def test_theme_head_script_handles_admin_auto_mode() -> None:
    base = (Path(__file__).resolve().parents[1] / "src/thelist/templates/base.html").read_text()
    head_script = base.split("<script nonce", 1)[1].split("</script>", 1)[0]
    # Django Admin stores "auto" in localStorage.theme; public pages must fall back to OS theme.
    assert 't !== "light" && t !== "dark"' in head_script


def test_valkey_password_wired_when_cache_url_has_no_password() -> None:
    from tests.conftest import PROD_DB, load_settings

    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "print(s.CACHES['default']['OPTIONS'].get('password', ''))"
    )
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "CACHE_URL": "redis://valkey:6379/0",
            "VALKEY_PASSWORD": "vp-secret",
        },
        code=code,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "vp-secret"
