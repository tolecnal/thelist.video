"""Background work for lists: link-preview images (spec §15)."""

import contextlib
import logging
from collections.abc import Sequence
from datetime import timedelta

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from procrastinate.contrib.django import app
from procrastinate.exceptions import AlreadyEnqueued

from thelist.lists import og
from thelist.lists.access import UNMODERATED, can_have_preview
from thelist.lists.models import MovieList

logger = logging.getLogger(__name__)


def _remove_file(name: str) -> None:
    if name:
        with contextlib.suppress(Exception):
            default_storage.delete(name)


def delete_og(lst: MovieList) -> None:
    """Remove every preview image of the list now (private and deleted lists have none)."""
    delete_og_many([lst])


def delete_og_many(lists: Sequence[MovieList]) -> None:
    """Remove every preview image of these lists, listing the og/ directory only once.

    Goes by file name prefix, not ``lst.og_image``: a render that raced this request may
    have written a newer file than the one this instance knows about.
    """
    if not lists:
        return
    prefixes = tuple(f"{lst.short_id}-" for lst in lists)
    files: list[str] = []
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        _, files = default_storage.listdir("og")
    for name in files:
        if name.startswith(prefixes):
            _remove_file(f"og/{name}")
    MovieList.objects.filter(pk__in=[lst.pk for lst in lists if lst.pk]).update(
        og_image="", og_hash=""
    )
    for lst in lists:
        lst.og_image = lst.og_hash = ""


def _prune_og(lst: MovieList, keep: str) -> None:
    """Remove the list's other preview files: earlier versions, and share-card variants
    stored before cards were drawn in memory only."""
    prefix = f"{lst.short_id}-"
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        _, files = default_storage.listdir("og")
        for name in files:
            if name.startswith(prefix) and f"og/{name}" != keep:
                _remove_file(f"og/{name}")


def queue_og(lst: MovieList) -> None:
    """Refresh the preview after commit; a private list loses its preview at once."""
    if not can_have_preview(lst):
        delete_og(lst)
        return

    def _defer() -> None:
        with contextlib.suppress(AlreadyEnqueued):
            render_og.configure(queueing_lock=f"og-{lst.pk}").defer(list_id=lst.pk)

    transaction.on_commit(_defer)


@app.task(name="lists.render_og")
def render_og(list_id: int) -> None:
    lst = MovieList.objects.select_related("owner").filter(pk=list_id).first()
    if lst is None:
        return
    if not can_have_preview(lst):
        delete_og(lst)
        return
    digest = og.og_hash(lst)
    if digest == lst.og_hash and lst.og_image and default_storage.exists(lst.og_image):
        _prune_og(lst, keep=lst.og_image)
        return
    name = default_storage.save(
        f"og/{lst.short_id}-{digest[:12]}.jpg", ContentFile(og.render_og(lst))
    )
    updated = (
        MovieList.objects.filter(pk=lst.pk)
        .exclude(visibility=MovieList.Visibility.PRIVATE)
        .filter(UNMODERATED)
        .update(og_image=name, og_hash=digest)
    )
    if not updated:  # deleted or made private while we rendered
        _remove_file(name)
        return
    _prune_og(lst, keep=name)


def queue_import(job_id: int) -> None:
    """Enqueue a bulk CSV / IMDb list import after commit."""

    def _defer() -> None:
        with contextlib.suppress(AlreadyEnqueued):
            import_list_items.configure(queueing_lock=f"import-{job_id}").defer(job_id=job_id)

    transaction.on_commit(_defer)


@app.task(name="lists.import_list_items")
def import_list_items(job_id: int) -> None:
    from thelist.lists.transfer import process_import_job

    process_import_job(job_id)


@app.periodic(cron="*/15 * * * *")
@app.task(name="lists.fail_stale_imports", queueing_lock="lists.fail_stale_imports")
def fail_stale_imports(timestamp: int) -> None:
    """Fail imports a dead or restarted worker left waiting or running."""
    from django.utils import timezone

    from thelist.lists.models import ListImport
    from thelist.lists.transfer import IMPORT_STALE_AFTER, STALE_IMPORT_ERROR

    now = timezone.now()
    ListImport.objects.filter(
        status__in=(ListImport.Status.QUEUED, ListImport.Status.RUNNING),
        created_at__lt=now - IMPORT_STALE_AFTER,
    ).update(status=ListImport.Status.FAILED, finished_at=now, errors=[STALE_IMPORT_ERROR])


IMPORT_RETENTION = timedelta(days=7)


@app.periodic(cron="55 4 * * *")
@app.task(name="lists.prune_imports", queueing_lock="lists.prune_imports")
def prune_imports(timestamp: int) -> None:
    """Finished imports hold what was pasted or uploaded; keep them a week, long enough
    to read the result."""
    from django.utils import timezone

    from thelist.lists.models import ListImport

    ListImport.objects.filter(
        status__in=(ListImport.Status.DONE, ListImport.Status.FAILED),
        created_at__lt=timezone.now() - IMPORT_RETENTION,
    ).delete()
