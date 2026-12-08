"""Security review leftovers: crafted input that caused 500s, and small hardening items."""

import contextlib
import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from django.core.cache import cache
from django.core.checks import run_checks
from django.db import IntegrityError, connection
from django.test import Client
from django.urls import reverse

from thelist.lists.models import MovieList, WatchedItem, WatchSession

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> None:
    cache.clear()


# ---- A CSV import with a huge field is refused, not a 500


@pytest.mark.django_db
def test_csv_with_a_huge_field_is_refused(client, user) -> None:  # type: ignore[no-untyped-def]
    from django.core.files.uploadedfile import SimpleUploadedFile

    lst = MovieList.objects.create(owner=user, title="Imports")
    client.force_login(user)
    body = b'Name,Year\n"' + b"x" * 200_000 + b'",1995\n'
    r = client.post(
        reverse("lists:item_import", kwargs={"short_id": lst.short_id}),
        {"csv_file": SimpleUploadedFile("big.csv", body, content_type="text/csv")},
        HTTP_HX_REQUEST="true",
    )
    assert r.status_code == 200
    assert "read that CSV" in r.content.decode()


# ---- Policy acceptance: one row per user and version


@pytest.mark.django_db
def test_policy_acceptance_is_unique_per_version(make_user) -> None:  # type: ignore[no-untyped-def]
    from thelist.accounts.models import PolicyAcceptance

    user = make_user()
    PolicyAcceptance.objects.create(user=user, version="v1")
    with pytest.raises(IntegrityError):
        PolicyAcceptance.objects.create(user=user, version="v1")


# ---- Watch toggle: a concurrent un-tick between insert and read is not a 500


@contextlib.contextmanager
def _deleted_right_after_insert() -> Iterator[None]:
    table = WatchedItem._meta.db_table
    hit = False

    def wrapper(execute, sql, params, many, context):  # type: ignore[no-untyped-def]
        nonlocal hit
        result = execute(sql, params, many, context)
        if not hit and sql.startswith(f'INSERT INTO "{table}"'):
            hit = True
            execute(f'DELETE FROM "{table}"', None, False, context)  # noqa: S608
        return result

    with connection.execute_wrapper(wrapper):
        yield
    assert hit


@pytest.mark.django_db
def test_watch_toggle_survives_a_concurrent_untick(make_user, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    owner = make_user("owner@example.com")
    movie = make_movie(4245, "Race Film")
    lst = make_list(owner, "Racy", movies=[movie])
    c = Client()
    c.force_login(owner)
    c.post(reverse("lists:watch_create", kwargs={"short_id": lst.short_id}), {"name": "Run"})
    session = WatchSession.objects.get(list=lst)
    with _deleted_right_after_insert():
        r = c.post(
            reverse("lists:watch_toggle", kwargs={"session_id": session.pk}),
            {"movie_id": movie.pk},
        )
    assert r.status_code == 302


# ---- TMDB data: odd types and values are dropped, oversized responses refused


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("raw", "kept"),
    [(142, 142), (-5, None), (0, None), (2**40, None), ("142", None), (True, None), (None, None)],
)
def test_runtime_is_validated(raw, kept) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog.importer import apply_details
    from thelist.catalog.models import Movie

    movie = Movie(tmdb_id=1)
    apply_details(movie, {"title": "Heat", "runtime": raw})
    movie.refresh_from_db()
    assert movie.runtime == kept


@pytest.mark.django_db
def test_genres_of_the_wrong_shape_are_skipped() -> None:
    from thelist.catalog.importer import apply_details
    from thelist.catalog.models import Movie

    movie = Movie(tmdb_id=1)
    genres = ["Drama", None, 7, {"name": 5}, {"name": "Crime"}, {}]
    apply_details(movie, {"title": "Heat", "genres": genres})
    movie.refresh_from_db()
    assert movie.genres == ["Crime"]
    apply_details(movie, {"title": "Heat", "genres": "Drama"})
    assert movie.genres == []


# ---- htmx never evaluates code or runs script tags from responses


def test_htmx_does_not_eval_or_run_scripts() -> None:
    base = (ROOT / "src/thelist/templates/base.html").read_text()
    config = json.loads(re.search(r"name=\"htmx-config\" content='([^']+)'", base).group(1))  # type: ignore[union-attr]
    assert config["allowEval"] is False
    assert config["allowScriptTags"] is False


# ---- 429 answers are never cached


@pytest.mark.django_db
def test_rate_limited_answers_are_not_cached() -> None:
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key="ratelimit.browse", defaults={"value": "1/m"})
    cache.clear()
    c = Client()
    c.get("/lists/browse/")
    r = c.get("/lists/browse/")
    assert r.status_code == 429
    assert "no-store" in r["Cache-Control"]


# ---- The sitemap shares the anonymous browse budget


@pytest.mark.django_db
def test_sitemap_is_rate_limited() -> None:
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key="ratelimit.browse", defaults={"value": "1/m"})
    cache.clear()
    c = Client()
    assert c.get("/sitemap.xml").status_code == 200
    assert c.get("/sitemap.xml").status_code == 429


# ---- DEBUG never runs behind the production server


def test_debug_fails_the_deploy_check(settings) -> None:  # type: ignore[no-untyped-def]
    settings.DEBUG = True
    ids = [m.id for m in run_checks(include_deployment_checks=True)]
    assert "thelist.E002" in ids


def test_debug_off_passes_the_deploy_check(settings) -> None:  # type: ignore[no-untyped-def]
    settings.DEBUG = False
    ids = [m.id for m in run_checks(include_deployment_checks=True)]
    assert "thelist.E002" not in ids


def test_entrypoint_runs_the_deploy_check() -> None:
    entry = (ROOT / "docker/entrypoint.sh").read_text()
    for role in ("app)", "worker)"):
        block = entry[entry.index(f"  {role}") :].split(";;")[0]
        assert "python manage.py check --deploy --fail-level ERROR" in block


# ---- Valkey runs as its own user, and its password stays out of process arguments


def _valkey() -> dict:  # type: ignore[type-arg]
    return yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["valkey"]  # type: ignore[no-any-return]


def test_valkey_runs_unprivileged() -> None:
    assert _valkey()["user"] == "999:1000"


def test_valkey_healthcheck_keeps_password_out_of_argv() -> None:
    test = " ".join(_valkey()["healthcheck"]["test"])
    assert " -a " not in test
    assert "VALKEYCLI_AUTH" in test


def test_dev_overlay_still_starts_with_debug() -> None:
    # compose.dev.yaml turns DEBUG on; its commands must not go through the deploy check.
    dev = yaml.safe_load((ROOT / "compose.dev.yaml").read_text())["services"]
    for name in ("app", "worker"):
        assert dev[name]["environment"]["DJANGO_DEBUG"] == "1"
        command = " ".join(dev[name].get("command", []))
        assert "migrate_locked" in command and "check --deploy" not in command, name
