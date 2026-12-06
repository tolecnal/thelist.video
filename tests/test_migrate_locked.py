import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
from django.conf import settings
from django.core.management import CommandError, call_command

from thelist.core.management.commands.migrate_locked import MIGRATE_LOCK_ID

pytestmark = pytest.mark.django_db(transaction=True)

TARGET = "thelist.core.management.commands.migrate_locked.call_command"


def _connect() -> psycopg.Connection:
    db = settings.DATABASES["default"]
    return psycopg.connect(
        host=db["HOST"],
        port=db["PORT"],
        user=db["USER"],
        password=db["PASSWORD"],
        dbname=db["NAME"],
        autocommit=True,
    )


def _lock_is_free() -> bool:
    with _connect() as conn:
        row = conn.execute("SELECT pg_try_advisory_lock(%s)", (MIGRATE_LOCK_ID,)).fetchone()
        assert row is not None
        if row[0]:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATE_LOCK_ID,))
        return bool(row[0])


@contextmanager
def _hold_lock_in_other_connection(release_after: float | None = None) -> Iterator[None]:
    conn = _connect()
    conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATE_LOCK_ID,))
    timer = None
    if release_after is not None:
        timer = threading.Timer(release_after, conn.close)  # closing the session releases it
        timer.start()
    try:
        yield
    finally:
        if timer:
            timer.join()
        conn.close()


def test_runs_migrate_and_releases_lock(mocker) -> None:
    m = mocker.patch(TARGET)
    call_command("migrate_locked")
    m.assert_called_once_with("migrate", interactive=False)
    assert _lock_is_free()


def test_releases_lock_when_migrate_fails(mocker) -> None:
    mocker.patch(TARGET, side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        call_command("migrate_locked")
    assert _lock_is_free()


def test_waits_for_lock_then_times_out(mocker) -> None:
    m = mocker.patch(TARGET)
    with (
        _hold_lock_in_other_connection(),
        pytest.raises(CommandError, match="could not acquire migration lock"),
    ):
        call_command("migrate_locked", timeout=2)
    m.assert_not_called()


def test_second_runner_proceeds_after_first_releases(mocker) -> None:
    m = mocker.patch(TARGET)
    start = time.monotonic()
    with _hold_lock_in_other_connection(release_after=1.5):
        call_command("migrate_locked", timeout=5)
    assert time.monotonic() - start >= 1.4
    m.assert_called_once()
