"""Background tasks for the core app (discovered by procrastinate's Django integration)."""

from datetime import UTC, datetime

from django.core.cache import cache
from procrastinate.contrib.django import app

HEARTBEAT_KEY = "worker:heartbeat"


@app.task(name="core.ping")
def ping() -> str:
    return "pong"


@app.periodic(cron="*/5 * * * *")
@app.task(name="core.heartbeat")
def heartbeat(timestamp: int) -> None:
    """Record that a worker is alive; admin dashboards read this key."""
    cache.set(HEARTBEAT_KEY, datetime.fromtimestamp(timestamp, tz=UTC).isoformat(), 900)
