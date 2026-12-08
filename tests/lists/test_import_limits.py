"""Bulk imports: a user can't queue unbounded TMDB work, and stuck jobs don't stay "running"."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from thelist.lists import tasks, transfer
from thelist.lists.models import ListImport, MovieList

pytestmark = pytest.mark.django_db
S = ListImport.Status


@pytest.fixture
def lst(user):  # type: ignore[no-untyped-def]
    return MovieList.objects.create(owner=user, title="Imports")


def _job(lst, status: str, age: timedelta = timedelta()) -> ListImport:  # type: ignore[no-untyped-def]
    job = ListImport.objects.create(
        list=lst, user=lst.owner, status=status, entries=[{"title": "x"}]
    )
    ListImport.objects.filter(pk=job.pk).update(created_at=timezone.now() - age)
    return job


def _start(client, lst):  # type: ignore[no-untyped-def]
    client.force_login(lst.owner)
    return client.post(
        reverse("lists:item_import", kwargs={"short_id": lst.short_id}),
        {"raw_lines": "Heat (1995)"},
        HTTP_HX_REQUEST="true",
    )


def test_import_refused_while_user_has_too_many_active_jobs(client, lst) -> None:  # type: ignore[no-untyped-def]
    other = MovieList.objects.create(owner=lst.owner, title="Other list")
    _job(lst, S.QUEUED)
    _job(other, S.RUNNING)  # the cap is per user, across lists
    assert transfer.MAX_ACTIVE_IMPORTS == 2
    r = _start(client, lst)
    assert r.status_code == 429
    assert "already importing" in r.content.decode()
    assert ListImport.objects.filter(user=lst.owner).count() == 2


def test_finished_and_stale_jobs_do_not_count(client, lst) -> None:  # type: ignore[no-untyped-def]
    _job(lst, S.DONE)
    _job(lst, S.FAILED)
    _job(lst, S.RUNNING, age=transfer.IMPORT_STALE_AFTER + timedelta(minutes=1))
    _job(lst, S.QUEUED, age=transfer.IMPORT_STALE_AFTER + timedelta(minutes=1))
    r = _start(client, lst)
    assert r.status_code == 200


def test_fail_stale_imports_marks_stuck_jobs_failed(lst) -> None:  # type: ignore[no-untyped-def]
    stuck = _job(lst, S.RUNNING, age=transfer.IMPORT_STALE_AFTER + timedelta(minutes=1))
    waiting = _job(lst, S.QUEUED, age=transfer.IMPORT_STALE_AFTER + timedelta(minutes=1))
    fresh = _job(lst, S.RUNNING)
    done = _job(lst, S.DONE, age=timedelta(days=2))
    tasks.fail_stale_imports(timestamp=0)
    for job in (stuck, waiting, fresh, done):
        job.refresh_from_db()
    assert stuck.status == waiting.status == S.FAILED
    assert stuck.finished_at is not None
    assert stuck.errors == ["The import stopped before it finished. Please try again."]
    assert fresh.status == S.RUNNING
    assert done.status == S.DONE


def test_fail_stale_imports_runs_periodically(procrastinate_app) -> None:  # type: ignore[no-untyped-def]
    periodic = {
        t.task.name: t.cron for t in procrastinate_app.periodic_registry.periodic_tasks.values()
    }
    assert periodic["lists.fail_stale_imports"] == "*/15 * * * *"


def test_empty_import_error_is_shown(client, lst) -> None:  # type: ignore[no-untyped-def]
    # base.html's htmx responseHandling swaps 2xx and 429 only: a 400 would show nothing.
    client.force_login(lst.owner)
    r = client.post(
        reverse("lists:item_import", kwargs={"short_id": lst.short_id}),
        {"raw_lines": "   "},
        HTTP_HX_REQUEST="true",
    )
    assert r.status_code == 200
    assert "No movies found to import" in r.content.decode()
