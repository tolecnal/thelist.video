"""TMDB movie search, cached in Valkey for 24 h (spec §10)."""

import contextlib
import hashlib
import unicodedata
from dataclasses import dataclass
from typing import Any

from django.core.cache import cache

from thelist.catalog import tmdb
from thelist.catalog.models import Movie

CACHE_TTL = 24 * 60 * 60
MAX_QUERY = 100
MIN_QUERY = 2


@dataclass(frozen=True)
class SearchResult:
    tmdb_id: int
    title: str
    year: int | None
    movie: Movie | None  # set when the movie is already cached locally
    poster_path: str = ""  # TMDB's, for the search thumbnail


def normalise_query(q: str) -> str:
    q = unicodedata.normalize("NFKC", q or "").casefold()
    return " ".join(q.split())[:MAX_QUERY].strip()


def _year(value: Any) -> int | None:
    try:
        return int(str(value)[:4]) if value else None
    except ValueError:
        return None


def _fetch(query: str, page: int) -> list[dict[str, Any]]:
    key = f"tmdb:search:v2:{hashlib.sha256(query.encode()).hexdigest()}:{page}"
    cached = None
    with contextlib.suppress(Exception):
        cached = cache.get(key)
    if cached is not None:
        return list(cached)
    data = tmdb.get_client(interactive=True, source="search").search_movies(query, page)
    rows = [
        {
            "tmdb_id": int(r["id"]),
            "title": r.get("title") or "",
            "year": _year(r.get("release_date")),
            "poster_path": r.get("poster_path") or "",
        }
        for r in data.get("results") or []
        if not r.get("adult") and r.get("id")
    ]
    with contextlib.suppress(Exception):
        cache.set(key, rows, CACHE_TTL)
    return rows


def search_movies(q: str, page: int = 1) -> list[SearchResult]:
    """Search TMDB. Raises tmdb.TmdbError when TMDB can't be asked right now."""
    query = normalise_query(q)
    if len(query) < MIN_QUERY:
        return []
    rows = _fetch(query, page)
    ids = [r["tmdb_id"] for r in rows]
    adult = set(
        Movie.objects.filter(tmdb_id__in=ids, is_adult=True).values_list("tmdb_id", flat=True)
    )
    cached = (
        Movie.objects.visible()
        .select_related("default_poster")
        .defer("raw", "watch_providers")
        .in_bulk(ids, field_name="tmdb_id")
    )
    return [
        SearchResult(
            r["tmdb_id"], r["title"], r["year"], cached.get(r["tmdb_id"]), r["poster_path"]
        )
        for r in rows
        if r["tmdb_id"] not in adult
    ]
