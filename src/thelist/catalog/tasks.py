"""Catalog background jobs (discovered by procrastinate's Django integration)."""

import contextlib
import hashlib
import logging
import math
import os
import re
import time
from collections.abc import Iterable
from datetime import timedelta

from django.conf import settings
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from procrastinate import JobContext, RetryStrategy
from procrastinate.contrib.django import app
from procrastinate.exceptions import AlreadyEnqueued

from thelist.catalog import tmdb
from thelist.catalog.images import (
    InvalidImage,
    render_poster,
    render_provider_logo,
    render_thumb,
    thumb_name,
    write_image,
    write_thumb,
)
from thelist.catalog.importer import apply_details, enqueue_downloads
from thelist.catalog.models import Movie, Poster, SyncCursor, TmdbCall, WatchProvider
from thelist.catalog.thumbs import failed_thumbs, mark_thumb_failed
from thelist.core.site_settings import get_setting

CHANGES_CURSOR = "tmdb_changes"
TMDB_CALL_RETENTION = timedelta(days=2)  # rolled up per minute into MetricRollup
MAX_REFRESH_BATCH = 500  # per hourly run, while catching up on a backlog

logger = logging.getLogger(__name__)


DOWNLOAD_RETRY = RetryStrategy(max_attempts=3, exponential_wait=10)


@app.task(name="catalog.download_poster", retry=DOWNLOAD_RETRY, pass_context=True)
def download_poster(context: JobContext | None = None, *, poster_id: int) -> None:
    """Download one poster from TMDB and render its local sizes.

    TMDB being busy/down raises, so procrastinate retries; on the last attempt the poster is
    marked ``failed`` instead, so pages stop waiting for it. A missing or unusable image
    marks it ``failed`` at once. A later call can try again either way.
    """
    poster = Poster.objects.select_related("movie").filter(pk=poster_id).first()
    if poster is None or poster.status == Poster.Status.READY or poster.movie.is_adult:
        return
    poster.attempts += 1
    try:
        original = tmdb.get_client(interactive=False, source="download_poster").image(
            poster.file_path
        )
        poster.files = render_poster(poster, original)
    except (tmdb.TmdbNotFound, tmdb.TmdbInvalidImage, InvalidImage) as e:
        logger.warning("poster %s failed: %s", poster_id, e)
        poster.status, poster.error = Poster.Status.FAILED, str(e)[:500]
        poster.save(update_fields=["status", "error", "attempts"])
        return
    except tmdb.TmdbError as e:
        job = context.job if context is not None else None
        if job is not None and job.attempts >= (DOWNLOAD_RETRY.max_attempts or 0):
            logger.warning("poster %s failed after retries: %s", poster_id, e)
            poster.status, poster.error = Poster.Status.FAILED, str(e)[:500]
            poster.save(update_fields=["status", "error", "attempts"])
            return
        poster.save(update_fields=["attempts"])
        raise
    poster.status, poster.error = Poster.Status.READY, ""
    poster.save(update_fields=["status", "error", "attempts", "files"])


def queue_download(poster_id: int) -> None:
    """Download a poster after commit: once at a time, however often it is asked for."""

    def _defer() -> None:
        lock = f"poster-{poster_id}"
        with contextlib.suppress(AlreadyEnqueued):
            download_poster.configure(lock=lock, queueing_lock=lock).defer(poster_id=poster_id)

    transaction.on_commit(_defer)


def ensure_posters(posters: Iterable[Poster]) -> None:
    """Queue downloads for the posters the picker shows that aren't downloaded yet. Only
    those: a movie can have hundreds of posters, each about half a megabyte once resized."""
    for poster in posters:
        if poster.status == Poster.Status.PENDING and not poster.tmdb_removed:
            queue_download(poster.pk)


@app.task(name="catalog.refresh_movie", retry=RetryStrategy(max_attempts=5, exponential_wait=30))
def refresh_movie(movie_id: int) -> None:
    """Refetch one cached movie. A TMDB 404 flags it; it is never deleted."""
    movie = Movie.objects.filter(pk=movie_id).first()
    if movie is None:
        return
    try:
        data = tmdb.get_client(interactive=False, source="refresh_movie").movie(movie.tmdb_id)
    except tmdb.TmdbNotFound:
        movie.tmdb_missing, movie.last_synced_at = True, timezone.now()
        if movie.watch_providers is None:  # else refresh_stale would ask again every hour
            movie.watch_providers = {}
        movie.save(update_fields=["tmdb_missing", "last_synced_at", "watch_providers"])
        return
    with transaction.atomic():
        movie.tmdb_missing = False
        enqueue_downloads(apply_details(movie, data))


def queue_refresh(movie_id: int) -> None:
    """Queue a refresh after commit, at most once per movie at a time."""

    def _defer() -> None:
        with contextlib.suppress(AlreadyEnqueued):
            refresh_movie.configure(queueing_lock=f"refresh-movie-{movie_id}").defer(
                movie_id=movie_id
            )

    transaction.on_commit(_defer)


@app.periodic(cron="35 * * * *")
@app.task(name="catalog.sync_mdblist", queueing_lock="catalog.sync_mdblist", lock="mdblist")
def sync_mdblist(timestamp: int | None = None) -> None:
    """MDBList scores and parental guides: new movies first, then the stale ones."""
    from thelist.catalog import mdblist, mdblist_sync

    if mdblist.enabled():
        mdblist_sync.run(mdblist.get_client())


@app.task(name="catalog.download_provider_logo", retry=DOWNLOAD_RETRY, pass_context=True)
def download_provider_logo(context: JobContext | None = None, *, provider_id: int) -> None:
    """Download a provider's logo from TMDB and store it under media/providers/.

    One file per provider: ``providers/{id}-{hash8}.png``; the previous file is deleted
    once the row points at the new one. Failure handling mirrors ``download_poster``.
    """
    provider = WatchProvider.objects.filter(pk=provider_id).first()
    if provider is None or not provider.logo_path:
        return
    try:
        original = tmdb.get_client(interactive=False, source="provider_logo").image(
            provider.logo_path, "w92"
        )
        data = render_provider_logo(original)
    except (tmdb.TmdbNotFound, tmdb.TmdbInvalidImage, InvalidImage) as e:
        logger.warning("provider logo %s failed: %s", provider_id, e)
        WatchProvider.objects.filter(pk=provider_id, logo_path=provider.logo_path).update(
            status=WatchProvider.Status.FAILED, updated_at=timezone.now()
        )
        return
    except tmdb.TmdbError as e:
        job = context.job if context is not None else None
        if job is not None and job.attempts >= (DOWNLOAD_RETRY.max_attempts or 0):
            logger.warning("provider logo %s failed after retries: %s", provider_id, e)
            WatchProvider.objects.filter(pk=provider_id, logo_path=provider.logo_path).update(
                status=WatchProvider.Status.FAILED, updated_at=timezone.now()
            )
            return
        raise
    name = f"providers/{provider_id}-{hashlib.sha256(data).hexdigest()[:8]}.png"
    write_image(name, data)
    old = provider.logo
    # Only if TMDB's logo is still the one we fetched: a newer job owns the row otherwise.
    updated = WatchProvider.objects.filter(pk=provider_id, logo_path=provider.logo_path).update(
        logo=name, status=WatchProvider.Status.READY, updated_at=timezone.now()
    )
    stale = old if updated else name
    in_use = WatchProvider.objects.filter(pk=provider_id, logo=stale).exists()
    if stale and stale != (name if updated else old) and not in_use:
        with contextlib.suppress(FileNotFoundError):
            default_storage.delete(stale)


def queue_provider_logo(provider_id: int) -> None:
    """Queue a logo download after commit, at most once per provider at a time."""

    def _defer() -> None:
        lock = f"provider-logo-{provider_id}"
        with contextlib.suppress(AlreadyEnqueued):
            download_provider_logo.configure(lock=lock, queueing_lock=lock).defer(
                provider_id=provider_id
            )

    transaction.on_commit(_defer)


def queue_mdblist_sync() -> None:
    """After commit, queue a sync (once) so new movies get their scores within minutes."""
    from thelist.catalog import mdblist

    if not mdblist.enabled():
        return

    def _defer() -> None:
        with contextlib.suppress(AlreadyEnqueued):
            sync_mdblist.defer()

    transaction.on_commit(_defer)


@app.periodic(cron="17 3 * * *")
@app.task(name="catalog.check_changes", queueing_lock="catalog.check_changes")
def check_changes(timestamp: int) -> None:
    """Refresh cached movies that TMDB's changes feed lists (window: max 14 days).

    Scanning TMDB's global changes feed costs 60-1,000 calls per run, so it is skipped until
    the catalog reaches ``catalog.changes_feed_min_movies`` (below that, ``refresh_stale`` is
    vastly cheaper). Movies already synced within the last 24 hours are skipped.
    """
    if not getattr(settings, "CATALOG_BACKGROUND_SYNC", True):
        return
    min_movies = int(get_setting("catalog.changes_feed_min_movies"))
    if min_movies > 0 and Movie.objects.count() < min_movies:
        return
    now = timezone.now()
    today = now.date()
    cursor = SyncCursor.objects.filter(name=CHANGES_CURSOR).first()
    start = cursor.value.date() if cursor else today - timedelta(days=1)
    start = max(start, today - timedelta(days=tmdb.MAX_CHANGES_DAYS))
    changed = tmdb.get_client(interactive=False, source="check_changes").changed_movie_ids(
        start, today
    )
    stale_cutoff = now - timedelta(hours=24)
    with transaction.atomic():
        ids = list(
            Movie.objects.filter(tmdb_id__in=changed)
            .filter(Q(last_synced_at__lt=stale_cutoff) | Q(last_synced_at__isnull=True))
            .values_list("pk", flat=True)
        )
        Movie.objects.filter(pk__in=ids).update(tmdb_changed_at=now)
        for pk in ids:
            queue_refresh(pk)
        SyncCursor.objects.update_or_create(name=CHANGES_CURSOR, defaults={"value": now})


@app.periodic(cron="5 * * * *")
@app.task(name="catalog.refresh_stale", queueing_lock="catalog.refresh_stale")
def refresh_stale(timestamp: int) -> None:
    """Refresh the oldest movies, spreading a full pass over the refresh interval.

    A backlog (say, after a worker outage) is worked off within about a day, at most
    MAX_REFRESH_BATCH movies per run.
    """
    if not getattr(settings, "CATALOG_BACKGROUND_SYNC", True):
        return
    days = int(get_setting("catalog.refresh_interval_days"))
    cutoff = timezone.now() - timedelta(days=days)
    overdue = Movie.objects.filter(
        Q(last_synced_at__lt=cutoff)
        | Q(last_synced_at__isnull=True)
        | Q(watch_providers__isnull=True)  # fetched before we asked for watch providers
    )
    steady = math.ceil(Movie.objects.count() / (days * 24))
    batch = min(MAX_REFRESH_BATCH, max(1, steady, math.ceil(overdue.count() / 24)))
    stale = overdue.order_by(F("last_synced_at").asc(nulls_first=True)).values_list(
        "pk", flat=True
    )[:batch]
    for pk in stale:
        queue_refresh(pk)


@app.periodic(cron="40 4 * * *")
@app.task(name="catalog.prune_tmdb_calls")
def prune_tmdb_calls(timestamp: int) -> None:
    TmdbCall.objects.filter(created_at__lt=timezone.now() - TMDB_CALL_RETENTION).delete()


THUMB_RETENTION_DAYS = 30
# TMDB image paths look like "/kqjL17yufvn9OVLyXYpvtyrFfak.jpg"; anything else is refused.
_THUMB_PATH = re.compile(r"/[A-Za-z0-9_-]+\.(jpg|jpeg|png|webp)")  # used with fullmatch


THUMB_RETRY = RetryStrategy(max_attempts=3, exponential_wait=10)


@app.task(
    name="catalog.fetch_thumb",
    priority=-1,  # behind list poster downloads
    retry=THUMB_RETRY,
    pass_context=True,
)
def fetch_thumb(context: JobContext | None = None, *, tmdb_id: int, poster_path: str) -> None:
    """Download TMDB's small thumbnail for a search hit and keep it as WebP."""
    if not _THUMB_PATH.fullmatch(poster_path) or default_storage.exists(thumb_name(tmdb_id)):
        return
    try:
        data = tmdb.get_client(interactive=False, source="fetch_thumb").image(
            poster_path, size="w154"
        )
        write_thumb(tmdb_id, render_thumb(data))
    except (tmdb.TmdbNotFound, tmdb.TmdbInvalidImage, InvalidImage) as e:
        logger.warning("thumbnail for %s failed: %s", tmdb_id, e)
        mark_thumb_failed(tmdb_id)
    except tmdb.TmdbError as e:
        job = context.job if context is not None else None
        if job is not None and job.attempts >= (THUMB_RETRY.max_attempts or 0):
            logger.warning("thumbnail for %s failed after retries: %s", tmdb_id, e)
            mark_thumb_failed(tmdb_id)
            return
        raise


def queue_thumbs(results: list) -> None:  # type: ignore[type-arg]
    """Queue thumbnails for search hits without a usable poster of our own. Paths come only
    from TMDB's own (cached) search response, never from the request."""
    from thelist.catalog.templatetags.posters import own_poster

    candidates = [r for r in results if own_poster(r) is None and r.poster_path]
    failed = failed_thumbs([r.tmdb_id for r in candidates])
    for r in candidates:
        if r.tmdb_id in failed or default_storage.exists(thumb_name(r.tmdb_id)):
            continue
        with contextlib.suppress(AlreadyEnqueued):
            fetch_thumb.configure(queueing_lock=f"thumb-{r.tmdb_id}").defer(
                tmdb_id=r.tmdb_id, poster_path=r.poster_path
            )


@app.periodic(cron="45 4 * * 0")
@app.task(name="catalog.prune_thumbs", queueing_lock="catalog.prune_thumbs")
def prune_thumbs(timestamp: int) -> None:
    """Thumbnails are a cache: drop ones older than THUMB_RETENTION_DAYS (refetched on use)."""
    directory = default_storage.path("thumbs")
    if not os.path.isdir(directory):
        return
    cutoff = time.time() - THUMB_RETENTION_DAYS * 86400
    with os.scandir(directory) as entries:
        for entry in entries:
            with contextlib.suppress(FileNotFoundError):
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    os.unlink(entry.path)
