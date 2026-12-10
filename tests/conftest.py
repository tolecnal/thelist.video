import json
import os
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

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
        {"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "thelist.video"},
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


def record_mfa_session(
    client: Any, user: Any, *, auth_type: str = "webauthn", age_seconds: float = 0.0
) -> None:
    """Record an MFA authentication in ``client``'s session (as allauth does after 2FA/passkey)."""
    import time

    from allauth.account.internal.flows import login as login_flow

    session = client.session
    session[login_flow._AUTHENTICATION_METHODS_USER_SESSION_KEY] = str(user.pk)
    session[login_flow.AUTHENTICATION_METHODS_SESSION_KEY] = [
        {"method": "mfa", "type": auth_type, "at": time.time() - age_seconds}
    ]
    session.save()


@pytest.fixture
def mfa_login():  # type: ignore[no-untyped-def]
    """Log ``user`` into ``client`` with a fresh MFA authentication record."""

    def _login(client: Any, user: Any, *, auth_type: str = "webauthn", age_seconds: float = 0.0):  # type: ignore[no-untyped-def]
        client.force_login(user)
        record_mfa_session(client, user, auth_type=auth_type, age_seconds=age_seconds)
        return client

    return _login


def record_reauthentication(client: Any, user: Any) -> Any:
    """Record a just-now re-authentication in ``client``'s session, so allauth (and the
    export views) skip asking again."""
    import time

    from allauth.account import app_settings
    from allauth.account.internal.flows import login as login_flow
    from allauth.mfa.adapter import get_adapter as get_mfa_adapter

    from thelist.accounts.admin_access import MFA_ADMIN_TYPES

    method = (
        "mfa"
        if get_mfa_adapter().is_mfa_enabled(user, types=MFA_ADMIN_TYPES)
        else next(iter(app_settings.REAUTHENTICATION_METHODS))
    )
    session = client.session
    session[login_flow._AUTHENTICATION_METHODS_USER_SESSION_KEY] = str(user.pk)
    session[login_flow.AUTHENTICATION_METHODS_SESSION_KEY] = [
        {
            "method": method,
            "at": time.time(),
            "reauthenticated": True,
        }
    ]
    session.save()
    return client


@pytest.fixture
def fresh_login(client):  # type: ignore[no-untyped-def]
    """Log in and record a just-now authentication, so allauth skips reauthentication."""

    def _login(user):  # type: ignore[no-untyped-def]
        client.force_login(user)
        return record_reauthentication(client, user)

    return _login


@pytest.fixture
def make_movie(db):  # type: ignore[no-untyped-def]
    from thelist.catalog.models import Movie, Poster

    def _make(tmdb_id: int, title: str = "", *, poster_ready: bool = False, **kw: Any) -> Movie:
        movie = Movie.objects.create(tmdb_id=tmdb_id, title=title or f"Movie {tmdb_id}", **kw)
        poster = Poster.objects.create(
            movie=movie, file_path=f"/{tmdb_id}.jpg", width=1000, height=1500
        )
        if poster_ready:
            poster.status = Poster.Status.READY
            poster.files = {
                f: {w: f"posters/{tmdb_id}/hash-{w}.{f}" for w in ("185", "342", "500")}
                for f in ("avif", "webp", "jpg")
            }
            poster.save()
        movie.default_poster = poster
        movie.save()
        return movie

    return _make


@pytest.fixture
def make_list(db):  # type: ignore[no-untyped-def]
    from thelist.catalog.models import Movie
    from thelist.lists.models import ListItem, MovieList

    def _make(
        owner: Any,
        title: str = "My list",
        *,
        visibility: str = MovieList.Visibility.PUBLIC,
        movies: list[Movie] = (),  # type: ignore[assignment]
        **kw: Any,
    ) -> MovieList:
        lst = MovieList.objects.create(owner=owner, title=title, visibility=visibility, **kw)
        for i, movie in enumerate(movies):
            ListItem.objects.create(list=lst, movie=movie, position=i)
        return lst

    return _make


@pytest.fixture(autouse=True)
def _metrics_not_paused() -> None:
    """The metrics pause after a Valkey failure is per process: don't let it leak."""
    from thelist.core import metrics

    metrics._paused_until = 0.0
