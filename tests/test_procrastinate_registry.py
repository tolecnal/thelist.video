"""Procrastinate registers each task once; only its start-up chatter is quieted."""

from collections import Counter

from django.conf import settings


def test_periodic_tasks_registered_once(procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    names = Counter(
        t.task.name for t in procrastinate_app.periodic_registry.periodic_tasks.values()
    )
    assert {"catalog.sync_mdblist", "catalog.refresh_stale"} <= set(names)
    assert all(count == 1 for count in names.values()), names
    crons = {
        t.task.name: t.cron for t in procrastinate_app.periodic_registry.periodic_tasks.values()
    }
    assert crons == {
        "accounts.clear_expired_sessions": "13 4 * * *",
        "accounts.prune_exports": "0 * * * *",
        "accounts.prune_unverified_users": "*/15 * * * *",
        "accounts.sync_staff_flags": "23 * * * *",
        "catalog.check_changes": "17 3 * * *",
        "catalog.prune_thumbs": "45 4 * * 0",
        "catalog.prune_tmdb_calls": "40 4 * * *",
        "catalog.refresh_stale": "5 * * * *",
        "catalog.sync_mdblist": "35 * * * *",
        "core.heartbeat": "*/5 * * * *",
        "core.prune_metrics": "50 4 * * *",
        "core.remove_old_jobs": "7 * * * *",
        "core.rollup_metrics": "* * * * *",
        "lists.fail_stale_imports": "*/15 * * * *",
        "lists.prune_imports": "55 4 * * *",
    }


def test_only_startup_loggers_quieted() -> None:
    loggers = settings.LOGGING["loggers"]
    assert loggers["procrastinate.periodic"]["level"] == "WARNING"
    assert loggers["procrastinate.blueprints"]["level"] == "WARNING"
    for name in ("procrastinate", "procrastinate.worker", "procrastinate.jobs"):
        assert name not in loggers
