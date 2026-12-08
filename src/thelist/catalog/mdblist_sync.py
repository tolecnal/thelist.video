"""MDBList responses into MovieScores rows, and choosing which movies to fetch."""

import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from django.db.models import F, Q, QuerySet
from django.utils import timezone

from thelist.catalog import mdblist
from thelist.catalog.models import SCORE_SITES, Movie, MovieScores
from thelist.core.site_settings import get_setting

logger = logging.getLogger(__name__)

MAX_SUMMARY = 1000
MAX_VOTES = 2**31 - 1
# A site path: starts with one slash, non-empty, no scheme or host, no odd characters.
SAFE_PATH = re.compile(r"/(?!/)[A-Za-z0-9._~%/\-]{1,300}")
PARENTAL_KEYS = ("violence", "nudity", "language", "drinking")
EMPTY_SCORES: dict[str, Any] = {
    "rt_critic": None,
    "rt_critic_votes": None,
    "rt_certified_fresh": False,
    "rt_audience": None,
    "rt_audience_votes": None,
    "imdb_rating": None,
    "imdb_votes": None,
    "metacritic": None,
    "metacritic_votes": None,
    "letterboxd_rating": None,
    "letterboxd_votes": None,
    "links": {},
}


def _number(value: Any, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
        return None
    try:
        number = float(value)
    except ValueError, OverflowError:
        return None
    return number if 0 <= number <= high else None


def _int(value: Any, high: float) -> int | None:
    number = _number(value, high)
    return round(number) if number is not None else None


def _decimal(value: Any, high: float, places: str) -> Decimal | None:
    number = _number(value, high)
    if number is None:
        return None
    try:
        return Decimal(str(number)).quantize(Decimal(places))
    except InvalidOperation:
        return None


def parse_scores(data: dict[str, Any]) -> dict[str, Any]:
    """MovieScores score fields from an MDBList movie (single or batch shape)."""
    fields = dict(EMPTY_SCORES, links={})
    ratings = data.get("ratings")
    by_source = {
        r["source"]: r
        for r in (ratings if isinstance(ratings, list) else [])
        if isinstance(r, dict) and isinstance(r.get("source"), str)
    }

    def rating(source: str) -> dict[str, Any]:
        return by_source.get(source) or {}

    tomatoes, popcorn = rating("tomatoes"), rating("popcorn")
    imdb, metacritic, letterboxd = rating("imdb"), rating("metacritic"), rating("letterboxd")
    fields["rt_critic"] = _int(tomatoes.get("score"), 100)
    fields["rt_critic_votes"] = _int(tomatoes.get("votes"), MAX_VOTES)
    fields["rt_certified_fresh"] = fields["rt_critic"] is not None and tomatoes.get("fresh") == 1
    fields["rt_audience"] = _int(popcorn.get("score"), 100)
    fields["rt_audience_votes"] = _int(popcorn.get("votes"), MAX_VOTES)
    fields["imdb_rating"] = _decimal(imdb.get("value"), 10, "0.1")
    fields["imdb_votes"] = _int(imdb.get("votes"), MAX_VOTES)
    fields["metacritic"] = _int(metacritic.get("score"), 100)
    fields["metacritic_votes"] = _int(metacritic.get("votes"), MAX_VOTES)
    fields["letterboxd_rating"] = _decimal(letterboxd.get("value"), 5, "0.01")
    fields["letterboxd_votes"] = _int(letterboxd.get("votes"), MAX_VOTES)
    for source in SCORE_SITES:
        path = rating(source).get("url")
        if isinstance(path, str) and SAFE_PATH.fullmatch(path):
            fields["links"][source] = path
    return fields


def parse_parental(data: dict[str, Any]) -> dict[str, Any]:
    """MovieScores parental fields from a single-movie MDBList response."""
    raw = data.get("parental")
    parental: dict[str, Any] = raw if isinstance(raw, dict) else {}
    categories = []
    seen_keys: set[str] = set()
    raw_categories = parental.get("categories")
    for c in raw_categories if isinstance(raw_categories, list) else []:
        if not isinstance(c, dict) or c.get("key") not in PARENTAL_KEYS or c["key"] in seen_keys:
            continue
        seen_keys.add(c["key"])
        categories.append(
            {
                "key": c["key"],
                "label": str(c.get("label") or c["key"].title())[:40],
                "level": str(c.get("level") or "")[:20],
                "score": _int(c.get("score"), 5),
                "summary": str(c.get("summary") or "")[:MAX_SUMMARY],
            }
        )
    age = _int(parental.get("age"), 21)
    if age is None:
        age = _int(data.get("age_rating"), 21)
    certification = data.get("certification")
    return {
        "parental": categories,
        "parental_age": age,
        "certification": certification[:20] if isinstance(certification, str) else "",
    }


def apply(movie: Movie, data: dict[str, Any] | None, *, with_parental: bool) -> MovieScores:
    """Store what MDBList said about ``movie``; ``data=None`` means it doesn't know it."""
    now = timezone.now()
    defaults: dict[str, Any] = dict(EMPTY_SCORES, links={}, fetched_at=now)
    if data is not None:
        defaults.update(parse_scores(data))
    if with_parental:
        defaults.update(
            parse_parental(data or {}) | {"parental_fetched_at": now},
        )
    scores, _ = MovieScores.objects.update_or_create(movie=movie, defaults=defaults)
    return scores


# Stop while the key still has this many requests left today, for other tools sharing it.
KEY_RESERVE = 25


class Client(Protocol):
    remaining: int | None

    def movie(self, tmdb_id: int) -> dict[str, Any] | None: ...

    def movies(self, tmdb_ids: list[int]) -> list[dict[str, Any]]: ...


class _Stop(Exception):
    """Ends a run. ``failed``: MDBList itself failed (worth a WARNING), not a limit."""

    def __init__(self, reason: str, *, failed: bool = False) -> None:
        super().__init__(reason)
        self.failed = failed


def _next_utc_midnight(now: datetime) -> datetime:
    utc = now.astimezone(UTC)
    return (utc + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _ask(client: Client, now: datetime, call: Any, *args: Any) -> Any:
    """One MDBList request within our daily budget and the key's own remaining quota."""
    if client.remaining is not None and client.remaining <= KEY_RESERVE:
        mdblist.set_cooldown(_next_utc_midnight(now), now=now)
        raise _Stop(f"key has {client.remaining} requests left")
    try:
        mdblist.take_budget()
        result = call(*args)
    except mdblist.MdblistRateLimited as e:
        midnight = _next_utc_midnight(now)
        wait = min(max(e.retry_after, 60), max(60, int((midnight - now).total_seconds())))
        mdblist.set_cooldown(now + timedelta(seconds=wait), now=now)
        raise _Stop(str(e), failed=False) from None
    except mdblist.MdblistError as e:
        raise _Stop(str(e), failed=isinstance(e, mdblist.MdblistUnavailable)) from None
    if client.remaining is not None and client.remaining <= KEY_RESERVE:
        mdblist.set_cooldown(_next_utc_midnight(now), now=now)
    return result


def _eligible(qs: QuerySet[Any], prefix: str = "") -> QuerySet[Any]:
    return qs.filter(**{f"{prefix}is_adult": False, f"{prefix}tmdb_missing": False})


def _pages(qs: QuerySet[Any], size: int) -> Iterator[list[Any]]:
    """Successive first pages of ``qs``; each page's rows must drop out once handled."""
    seen: set[int] = set()
    while page := [row for row in qs[:size] if row.pk not in seen]:
        seen.update(row.pk for row in page)  # guards against a row that never drops out
        yield page


def run(client: Client, *, now: datetime | None = None) -> dict[str, int]:
    """Refresh stale ratings, then fetch new movies (newest first), then stale guides.

    Stops at the first rate limit, budget limit or MDBList failure; the next run carries on
    where this one stopped, since every handled movie gets a fresh timestamp.
    """
    now = now or timezone.now()
    done = {"new": 0, "refreshed": 0, "parental": 0}
    until = mdblist.cooldown_until()
    if until is not None and now < until:
        logger.info("mdblist sync paused until %s", until.isoformat())
        return done
    ratings_cutoff = now - timedelta(days=int(get_setting("mdblist.refresh_interval_days")))
    parental_cutoff = now - timedelta(days=int(get_setting("mdblist.parental_refresh_days")))
    client.remaining = None  # a long-lived client's count is from an earlier run
    try:
        # Ratings refresh first: one request per 200 movies, so a long backfill can't
        # starve it.
        stale = (
            _eligible(MovieScores.objects.filter(fetched_at__lt=ratings_cutoff), "movie__")
            .select_related("movie")
            .defer("movie__raw", "movie__watch_providers")
            .order_by("fetched_at", "pk")
        )
        for page in _pages(stale, mdblist.MAX_BATCH):
            ids = [s.movie.tmdb_id for s in page]
            found = {}
            for d in _ask(client, now, client.movies, ids):
                tmdb_id = d.get("ids", {}).get("tmdb") if isinstance(d.get("ids"), dict) else None
                if isinstance(tmdb_id, int) and not isinstance(tmdb_id, bool):
                    found[tmdb_id] = d
            for s in page:
                if s.movie.tmdb_id in found:
                    apply(s.movie, found[s.movie.tmdb_id], with_parental=False)
                else:  # absent this time: keep what we had, ask again next interval
                    MovieScores.objects.filter(pk=s.pk).update(fetched_at=timezone.now())
            done["refreshed"] += len(page)

        # Newest first, so a movie added today isn't queued behind the whole backfill.
        new = (
            _eligible(Movie.objects.filter(scores__isnull=True))
            .defer("raw", "watch_providers")
            .order_by("-pk")
        )
        for page in _pages(new, 50):
            for movie in page:
                apply(movie, _ask(client, now, client.movie, movie.tmdb_id), with_parental=True)
                done["new"] += 1

        old_guides = (
            _eligible(
                MovieScores.objects.filter(
                    Q(parental_fetched_at__lt=parental_cutoff) | Q(parental_fetched_at__isnull=True)
                ),
                "movie__",
            )
            .select_related("movie")
            .defer("movie__raw", "movie__watch_providers")
            .order_by(F("parental_fetched_at").asc(nulls_first=True), "pk")
        )
        for page in _pages(old_guides, 50):
            for s in page:
                apply(s.movie, _ask(client, now, client.movie, s.movie.tmdb_id), with_parental=True)
                done["parental"] += 1
    except _Stop as e:
        logger.log(
            logging.WARNING if e.failed else logging.INFO, "mdblist sync stopped early: %s", e
        )
    logger.info("mdblist sync: %s", done)
    return done
