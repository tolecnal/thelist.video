"""MDBList responses into MovieScores rows, and choosing which movies to fetch."""

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from django.utils import timezone

from thelist.catalog.models import SCORE_SITES, Movie, MovieScores

MAX_SUMMARY = 1000
MAX_VOTES = 2**31 - 1
# A site path: starts with one slash, no scheme or host, no odd characters.
SAFE_PATH = re.compile(r"^/(?!/)[A-Za-z0-9._~%/\-]{0,300}$")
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
    except ValueError:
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
        if isinstance(path, str) and SAFE_PATH.match(path):
            fields["links"][source] = path
    return fields


def parse_parental(data: dict[str, Any]) -> dict[str, Any]:
    """MovieScores parental fields from a single-movie MDBList response."""
    raw = data.get("parental")
    parental: dict[str, Any] = raw if isinstance(raw, dict) else {}
    categories = []
    for c in parental.get("categories") or []:
        if not isinstance(c, dict) or c.get("key") not in PARENTAL_KEYS:
            continue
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
