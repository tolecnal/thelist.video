from collections.abc import Iterator

import pytest
from django.core.cache import cache
from procrastinate import testing
from procrastinate.contrib.django import procrastinate_app

from thelist.core.tasks import heartbeat, ping


@pytest.fixture
def app() -> Iterator[object]:
    in_memory = testing.InMemoryConnector()
    with procrastinate_app.current_app.replace_connector(in_memory) as app:
        yield app


def test_ping_job_runs(app) -> None:
    ping.defer()
    app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)
    ping_jobs = [j for j in app.connector.jobs.values() if j["task_name"] == "core.ping"]
    assert [j["status"] for j in ping_jobs] == ["succeeded"]


def test_ping_returns_pong() -> None:
    assert ping() == "pong"


def test_heartbeat_sets_cache() -> None:
    cache.delete("worker:heartbeat")
    heartbeat(timestamp=1_700_000_000)
    assert cache.get("worker:heartbeat").startswith("2023-11-14T22:13:20")


def test_heartbeat_is_periodic_every_five_minutes(app) -> None:
    periodic = {t.task.name: t.cron for t in app.periodic_registry.periodic_tasks.values()}
    assert periodic[heartbeat.name] == "*/5 * * * *"
