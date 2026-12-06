import json
import os
import subprocess
import sys
from collections.abc import Iterator

import pytest
from procrastinate import testing
from procrastinate.contrib.django import procrastinate_app as _procrastinate_app

PROD_DB = "postgres://u:p@h/db"
TEST_FERNET_KEY = "Qz6v1bN3x0J4y2k8mH5pR7tW9uE1aS3dF6gK0lZxCvB="


def load_settings(
    env: dict[str, str], code: str = "import django; django.setup()"
) -> subprocess.CompletedProcess[str]:
    """Evaluate thelist.settings in a clean subprocess with only the given env."""
    full_env = {
        "PATH": os.environ["PATH"],
        "DJANGO_SETTINGS_MODULE": "thelist.settings",
        # Valid by default so production-mode tests get past this check; pass "" to omit.
        "FIELD_ENCRYPTION_KEYS": TEST_FERNET_KEY,
        "TMDB_READ_TOKEN": "test-token",
        **env,
    }
    return subprocess.run(
        [sys.executable, "-c", code], env=full_env, capture_output=True, text=True, check=False
    )


@pytest.fixture
def settings_prod() -> dict[str, object]:
    code = (
        "import json, django; django.setup(); from django.conf import settings as s; "
        "names = ['SECURE_PROXY_SSL_HEADER', 'SECURE_SSL_REDIRECT', 'SESSION_COOKIE_SECURE', "
        "'CSRF_COOKIE_SECURE', 'SECURE_HSTS_SECONDS', 'DEBUG']; "
        "print(json.dumps({n: getattr(s, n) for n in names}))"
    )
    r = load_settings(
        {"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "thelist.movie"},
        code=code,
    )
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    data["SECURE_PROXY_SSL_HEADER"] = tuple(data["SECURE_PROXY_SSL_HEADER"])
    return data


@pytest.fixture
def procrastinate_app() -> Iterator[object]:
    """Procrastinate app with an in-memory connector (no DB queue)."""
    in_memory = testing.InMemoryConnector()
    with _procrastinate_app.current_app.replace_connector(in_memory) as app:
        yield app


@pytest.fixture
def make_user(db):  # type: ignore[no-untyped-def]
    """Create a user with a (by default verified) email and current policy acceptance."""
    from allauth.account.models import EmailAddress

    from thelist.accounts.consent import record_acceptance
    from thelist.accounts.models import User

    def _make(email: str = "user@example.com", *, verified: bool = True, consent: bool = True):  # type: ignore[no-untyped-def]
        user = User.objects.create_user(email=email)
        EmailAddress.objects.create(user=user, email=email, verified=verified, primary=True)
        if consent:
            record_acceptance(user)
        return user

    return _make


@pytest.fixture
def user(make_user):  # type: ignore[no-untyped-def]
    return make_user()


@pytest.fixture
def passkey_for():  # type: ignore[no-untyped-def]
    from allauth.mfa.models import Authenticator

    def _make(user):  # type: ignore[no-untyped-def]
        return Authenticator.objects.create(
            user=user, type=Authenticator.Type.WEBAUTHN, data={"name": "test key"}
        )

    return _make


@pytest.fixture
def fresh_login(client):  # type: ignore[no-untyped-def]
    """Log in and record a just-now authentication, so allauth skips reauthentication."""
    import time

    from allauth.account import app_settings
    from allauth.account.internal.flows import login as login_flow

    def _login(user):  # type: ignore[no-untyped-def]
        client.force_login(user)
        session = client.session
        session[login_flow._AUTHENTICATION_METHODS_USER_SESSION_KEY] = str(user.pk)
        session[login_flow.AUTHENTICATION_METHODS_SESSION_KEY] = [
            {
                "method": next(iter(app_settings.REAUTHENTICATION_METHODS)),
                "at": time.time(),
                "reauthenticated": True,
            }
        ]
        session.save()
        return client

    return _login
