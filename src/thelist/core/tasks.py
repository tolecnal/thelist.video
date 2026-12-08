"""Background tasks for the core app (discovered by procrastinate's Django integration)."""

from datetime import UTC, datetime, timedelta

from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.utils import timezone
from procrastinate.contrib.django import app

from thelist.core import metrics
from thelist.core.models import MetricFlush, MetricRollup

HEARTBEAT_KEY = "worker:heartbeat"


@app.task(name="core.ping")
def ping() -> str:
    return "pong"


@app.periodic(cron="*/5 * * * *")
@app.task(name="core.heartbeat")
def heartbeat(timestamp: int) -> None:
    """Record that a worker is alive; admin dashboards read this key."""
    cache.set(HEARTBEAT_KEY, datetime.fromtimestamp(timestamp, tz=UTC).isoformat(), 900)


METRICS_RETENTION = timedelta(days=90)


@app.periodic(cron="* * * * *")
# lock: a slow run must finish before the next minute's run starts, not overlap it.
@app.task(
    name="core.rollup_metrics", queueing_lock="core.rollup_metrics", lock="core.rollup_metrics"
)
def rollup_metrics(timestamp: int) -> None:
    current = timezone.now().replace(second=0, microsecond=0)
    metrics.rollup_requests(current)
    metrics.rollup_tmdb(current)


@app.periodic(cron="50 4 * * *")
@app.task(name="core.prune_metrics", queueing_lock="core.prune_metrics")
def prune_metrics(timestamp: int) -> None:
    cutoff = timezone.now() - METRICS_RETENTION
    MetricRollup.objects.filter(minute__lt=cutoff).delete()
    MetricFlush.objects.filter(minute__lt=cutoff).delete()


# Finished jobs keep their arguments. Mail carries addresses and sign-in codes, so sent or
# failed mail goes within the hour; other finished jobs after a day, failures (shown on the
# admin dashboard) after two weeks.
MAIL_JOB_RETENTION_HOURS = 1
JOB_RETENTION_HOURS = 24
FAILED_JOB_RETENTION_HOURS = 14 * 24


@app.periodic(cron="7 * * * *")
@app.task(name="core.remove_old_jobs", queueing_lock="core.remove_old_jobs")
def remove_old_jobs(timestamp: int) -> None:
    from thelist.mail.models import QueuedEmail
    from thelist.mail.tasks import MAIL_QUEUE

    QueuedEmail.objects.filter(
        created_at__lt=timezone.now() - timedelta(hours=MAIL_JOB_RETENTION_HOURS)
    ).delete()
    delete = async_to_sync(app.job_manager.delete_old_jobs)
    delete(
        nb_hours=MAIL_JOB_RETENTION_HOURS,
        queue=MAIL_QUEUE,
        include_failed=True,
        include_cancelled=True,
        include_aborted=True,
    )
    delete(nb_hours=JOB_RETENTION_HOURS)
    delete(
        nb_hours=FAILED_JOB_RETENTION_HOURS,
        include_failed=True,
        include_cancelled=True,
        include_aborted=True,
    )
