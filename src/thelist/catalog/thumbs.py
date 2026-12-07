"""Bookkeeping for search-hit thumbnails that TMDB could not give us."""

from django.core.cache import cache

# A thumbnail TMDB refused (404, broken image) is not asked for again for this long.
FAILED_TTL = 24 * 3600


def _key(tmdb_id: int) -> str:
    return f"thumb-failed:{tmdb_id}"


def mark_thumb_failed(tmdb_id: int) -> None:
    cache.set(_key(tmdb_id), 1, FAILED_TTL)


def thumb_failed(tmdb_id: int) -> bool:
    return bool(cache.get(_key(tmdb_id)))
