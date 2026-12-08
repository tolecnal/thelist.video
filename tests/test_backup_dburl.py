"""docker/backup/dburl.sh: take the password out of a database URL, decoded, so it reaches
psql/pg_dump through PGPASSWORD rather than argv."""

import shutil
import subprocess
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[1] / "docker" / "backup"


def _split(url: str) -> tuple[str, str | None]:
    script = (
        f'source "{BACKUP / "dburl.sh"}"; unset PGPASSWORD; db_conn CONN "$1"; '
        'printf "%s\\n" "$CONN"; printf "%s" "${PGPASSWORD-<unset>}"'
    )
    bash = shutil.which("bash")
    assert bash is not None
    out = subprocess.run(
        [bash, "-c", script, "bash", url], check=True, capture_output=True, text=True
    ).stdout
    conn, _, password = out.partition("\n")
    return conn, None if password == "<unset>" else password


@pytest.mark.parametrize(
    ("url", "conn", "password"),
    [
        ("postgres://u:plain@db:5432/x", "postgres://u@db:5432/x", "plain"),
        (
            "postgres://u:p%40ss%25w%5Cd%3A@db:5432/x?sslmode=require",
            "postgres://u@db:5432/x?sslmode=require",
            "p@ss%w\\d:",
        ),
        ("postgres://u:%C3%A6%20x@db/x", "postgres://u@db/x", "æ x"),
        ("postgres://u@db/x", "postgres://u@db/x", None),
        ("postgres://db/x", "postgres://db/x", None),
        (
            "postgres://db:5432/mydb?application_name=ops@host",
            "postgres://db:5432/mydb?application_name=ops@host",
            None,
        ),
        ("postgres://u:p@ss@db:5432/x", "postgres://u@db:5432/x", "p@ss"),
        ("postgres://u:my%pass@db:5432/x", "postgres://u@db:5432/x", "my%pass"),
    ],
)
def test_db_conn_moves_decoded_password_to_pgpassword(url, conn, password) -> None:  # type: ignore[no-untyped-def]
    assert _split(url) == (conn, password)


def test_db_conn_clears_stale_pgpassword() -> None:
    script = (
        f'source "{BACKUP / "dburl.sh"}"; export PGPASSWORD=stale; '
        'db_conn CONN "postgres://u@db/x"; printf "%s" "${PGPASSWORD-<unset>}"'
    )
    bash = shutil.which("bash")
    assert bash is not None
    out = subprocess.run([bash, "-c", script], check=True, capture_output=True, text=True).stdout
    assert out == "<unset>"


def test_scripts_use_the_shared_helper() -> None:
    for name in ("backup.sh", "restore.sh", "selftest.sh"):
        text = (BACKUP / name).read_text()
        assert "dburl.sh" in text, name
        assert "PGPASSWORD=" not in text, name
    assert "dburl.sh" in (BACKUP / "Dockerfile").read_text()
