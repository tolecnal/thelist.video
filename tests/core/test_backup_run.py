from datetime import timedelta

import pytest
from django.utils import timezone

from thelist.core.models import BackupRun

pytestmark = pytest.mark.django_db


def test_backup_run_last_success() -> None:
    assert BackupRun.last_success() is None
    now = timezone.now()
    older = BackupRun.objects.create(
        started_at=now - timedelta(days=2), finished_at=now - timedelta(days=2), status="success"
    )
    newer = BackupRun.objects.create(
        started_at=now - timedelta(days=1), finished_at=now - timedelta(days=1), status="success"
    )
    BackupRun.objects.create(started_at=now, finished_at=now, status="failed", message="boom")
    BackupRun.objects.create(started_at=now, status="running")
    assert BackupRun.last_success() == newer != older


def test_backup_table_name_is_stable() -> None:
    # docker/backup/backup.sh writes this table with plain SQL.
    assert BackupRun._meta.db_table == "core_backuprun"
