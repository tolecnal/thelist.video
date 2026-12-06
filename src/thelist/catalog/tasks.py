"""Catalog background jobs (discovered by procrastinate's Django integration)."""

import logging
from functools import partial

from django.db import transaction
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from thelist.catalog import tmdb
from thelist.catalog.images import InvalidImage, render_poster
from thelist.catalog.models import Movie, Poster

logger = logging.getLogger(__name__)


@app.task(name="catalog.download_poster", retry=RetryStrategy(max_attempts=3, exponential_wait=10))
def download_poster(poster_id: int) -> None:
    """Download one poster from TMDB and render its local sizes.

    TMDB being busy/down raises, so procrastinate retries. A missing or unusable image
    marks the poster ``failed`` (no retry); a later call can try again.
    """
    poster = Poster.objects.select_related("movie").filter(pk=poster_id).first()
    if poster is None or poster.status == Poster.Status.READY:
        return
    poster.attempts += 1
    try:
        original = tmdb.get_client(interactive=False).image(poster.file_path)
        poster.files = render_poster(poster, original)
    except (tmdb.TmdbNotFound, InvalidImage) as e:
        logger.warning("poster %s failed: %s", poster_id, e)
        poster.status, poster.error = Poster.Status.FAILED, str(e)[:500]
        poster.save(update_fields=["status", "error", "attempts"])
        return
    except tmdb.TmdbError:
        poster.save(update_fields=["attempts"])
        raise
    poster.status, poster.error = Poster.Status.READY, ""
    poster.save(update_fields=["status", "error", "attempts", "files"])


def ensure_posters(movie: Movie) -> None:
    """Queue downloads for every poster of ``movie`` not yet downloaded (poster picker)."""
    pending = movie.posters.filter(status=Poster.Status.PENDING, tmdb_removed=False)
    for pk in pending.values_list("pk", flat=True):
        transaction.on_commit(partial(download_poster.defer, poster_id=pk))
