"""Bookkeeping for search-hit thumbnails that TMDB could not give us."""

import contextlib

from django.core.cache import cache

# A thumbnail TMDB refused (404, broken image) is not asked for again for this long.
FAILED_TTL = 24 * 3600


def _key(tmdb_id: int) -> str:
    return f"thumb-failed:{tmdb_id}"


def mark_thumb_failed(tmdb_id: int) -> None:
    with contextlib.suppress(Exception):
        cache.set(_key(tmdb_id), 1, FAILED_TTL)


def thumb_failed(tmdb_id: int) -> bool:
    try:
        return bool(cache.get(_key(tmdb_id)))
    except Exception:
        return False


def failed_thumbs(tmdb_ids: list[int]) -> set[int]:
    if not tmdb_ids:
        return set()
    key_map = {_key(tid): tid for tid in tmdb_ids}
    try:
        hits = cache.get_many(list(key_map))
    except Exception:
        return set()
    return {key_map[k] for k, v in hits.items() if v}
