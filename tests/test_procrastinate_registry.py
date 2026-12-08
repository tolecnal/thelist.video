"""Procrastinate registers each task once; only its start-up chatter is quieted."""

from collections import Counter

from django.conf import settings


def test_periodic_tasks_registered_once(procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    names = Counter(
        t.task.name for t in procrastinate_app.periodic_registry.periodic_tasks.values()
    )
    assert {"catalog.sync_mdblist", "catalog.refresh_stale"} <= set(names)
    assert all(count == 1 for count in names.values()), names


def test_only_startup_loggers_quieted() -> None:
    loggers = settings.LOGGING["loggers"]
    assert loggers["procrastinate.periodic"]["level"] == "WARNING"
    assert loggers["procrastinate.blueprints"]["level"] == "WARNING"
    for name in ("procrastinate", "procrastinate.worker", "procrastinate.jobs"):
        assert name not in loggers
