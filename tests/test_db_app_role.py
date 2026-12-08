"""Security review M3: the app and worker use a database role that is not a superuser.

The postgres image's own user (POSTGRES_USER) stays the superuser, for the container and
for backups. A second role owns the app's database and everything in it, so migrations
still work, but it can't run programs, read server files or create roles.
"""

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
import yaml
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
ROLE_SQL = ROOT / "docker/postgres/app-role.sql"
SCRATCH_DB = "thelist_roletest"
APP_ROLE = "thelist_app_roletest"
APP_PASSWORD = "role-test-only"


def _services() -> dict:  # type: ignore[type-arg]
    return yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]  # type: ignore[no-any-return]


# ---- Compose wiring


def test_postgres_creates_the_app_role_on_first_start() -> None:
    pg = _services()["postgres"]
    assert "./docker/postgres/initdb:/docker-entrypoint-initdb.d:ro" in pg["volumes"]
    assert "./docker/postgres:/opt/thelist/postgres:ro" in pg["volumes"]
    assert {"APP_DB_USER", "APP_DB_PASSWORD"} <= set(pg["environment"])
    initdb = list((ROOT / "docker/postgres/initdb").iterdir())
    assert [p.name for p in initdb] == ["10-app-role.sh"]
    assert "/opt/thelist/postgres/app-role.sh" in initdb[0].read_text()


def test_app_and_worker_never_get_superuser_credentials() -> None:
    for name in ("app", "worker"):
        env = _services()[name]["environment"]
        assert env["POSTGRES_PASSWORD"] == ""
        assert env["BACKUP_DATABASE_URL"] == ""


def test_env_example_uses_the_app_role() -> None:
    lines = (ROOT / ".env.example").read_text().splitlines()
    values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    assert urlsplit(values["DATABASE_URL"]).username == values["APP_DB_USER"]
    assert values["APP_DB_USER"] != values["POSTGRES_USER"]
    assert urlsplit(values["BACKUP_DATABASE_URL"]).username == values["POSTGRES_USER"]


# ---- The script, against a real database migrated by the superuser (an existing install)


def _url(dbname: str, user: str = "", password: str = "") -> str:
    parts = urlsplit(os.environ["DATABASE_URL"])
    netloc = parts.netloc
    if user:
        netloc = f"{user}:{password}@{parts.hostname}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, f"/{dbname}", "", ""))


def _admin(dbname: str = "postgres") -> psycopg.Connection:
    return psycopg.connect(_url(dbname), autocommit=True)


def _apply(conn: psycopg.Connection) -> None:
    conn.execute(sql.SQL("SET thelist.app_user = {}").format(sql.Literal(APP_ROLE)))
    conn.execute(sql.SQL("SET thelist.app_password = {}").format(sql.Literal(APP_PASSWORD)))
    conn.execute(ROLE_SQL.read_text())


def _drop(conn: psycopg.Connection) -> None:
    conn.execute(
        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(SCRATCH_DB))
    )
    conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(APP_ROLE)))


@pytest.fixture(scope="module")
def migrated() -> object:
    with _admin() as conn:
        _drop(conn)
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(SCRATCH_DB)))
    env = {**os.environ, "DATABASE_URL": _url(SCRATCH_DB)}
    subprocess.run(
        [sys.executable, "manage.py", "migrate", "--noinput", "-v", "0"],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )
    with _admin(SCRATCH_DB) as conn:
        _apply(conn)
    yield
    with _admin() as conn:
        _drop(conn)


def test_role_is_not_privileged(migrated) -> None:  # type: ignore[no-untyped-def]
    with _admin() as conn:
        row = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, "
            "rolcanlogin FROM pg_roles WHERE rolname = %s",
            [APP_ROLE],
        ).fetchone()
    assert row == (False, False, False, False, False, True)


def test_role_owns_the_database_and_every_object(migrated) -> None:  # type: ignore[no-untyped-def]
    with _admin(SCRATCH_DB) as conn:
        owner = conn.execute(
            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"
        ).fetchone()
        leftover = conn.execute(
            """
            SELECT 'class', c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND pg_get_userbyid(c.relowner) <> %(r)s
            UNION ALL
            SELECT 'proc', p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public' AND pg_get_userbyid(p.proowner) <> %(r)s
            UNION ALL
            SELECT 'type', t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
             WHERE n.nspname = 'public' AND pg_get_userbyid(t.typowner) <> %(r)s
            """,
            {"r": APP_ROLE},
        ).fetchall()
    assert owner == (APP_ROLE,)
    assert leftover == []


def test_script_can_run_again(migrated) -> None:  # type: ignore[no-untyped-def]
    with _admin(SCRATCH_DB) as conn:
        _apply(conn)


def test_role_can_migrate_but_not_escape(migrated) -> None:  # type: ignore[no-untyped-def]
    with psycopg.connect(_url(SCRATCH_DB, APP_ROLE, APP_PASSWORD), autocommit=True) as conn:
        # What future migrations do: alter tables, replace procrastinate's functions.
        conn.execute("ALTER TABLE procrastinate_jobs ADD COLUMN roletest integer")
        conn.execute("ALTER TABLE accounts_user ADD COLUMN roletest integer")
        fn = conn.execute(
            "SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n "
            "ON n.oid = p.pronamespace WHERE n.nspname = 'public' LIMIT 1"
        ).fetchone()
        assert fn
        conn.execute(sql.SQL("ALTER FUNCTION {} SET search_path = public").format(sql.SQL(fn[0])))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("COPY (SELECT 1) TO PROGRAM 'true'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT pg_read_file('/etc/passwd')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE ROLE roletest_intruder")


def test_app_role_script_does_not_put_password_in_psql_argv() -> None:
    script = (ROOT / "docker/postgres/app-role.sh").read_text()
    assert "-v app_password=" not in script
    assert r"\getenv app_password APP_DB_PASSWORD" in script
    initdb = (ROOT / "docker/postgres/initdb/10-app-role.sh").read_text()
    assert "exec " not in initdb
