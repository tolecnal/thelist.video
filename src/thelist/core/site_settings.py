"""Admin-tunable settings (spec §9 SiteSetting): DB value if set, else the default."""

import contextlib
import re
from typing import Any

from django.core.cache import cache

DEFAULTS: dict[str, int | str] = {
    "tmdb.requests_per_second": 20,
    "catalog.refresh_interval_days": 7,
    # Scanning TMDB's global /3/movie/changes feed costs 60-1,000 calls/night; only worth it
    # once the local catalog is huge (otherwise refresh_stale is far cheaper). Set 0 to force on.
    "catalog.changes_feed_min_movies": 5000,
    "ratelimit.search": "30/m",
    "ratelimit.write": "60/m",
    "ratelimit.export": "3/h",
    "ratelimit.report": "5/h",
    "ratelimit.poll": "300/m",  # pending posters asking whether they are ready
    "ratelimit.card": "60/m",  # share cards: each custom card is drawn on request
    "ratelimit.list_export": "30/m",  # CSV / Markdown downloads of a list
    "ratelimit.browse": "60/m",  # public list search: anonymous and uncached
    "ratelimit.list_view": "60/m",  # list pages: anonymous, each renders up to 100 movies
    "ratelimit.import": "10/h",  # bulk imports: each can make hundreds of TMDB calls
    "ratelimit.export_download": "10/h",  # account data downloads: decrypted on request
    "streaming.default_region": "NO",  # "where to watch" country for anonymous visitors
    "mdblist.refresh_interval_days": 7,
    "mdblist.parental_refresh_days": 90,
    "mdblist.daily_budget": 800,  # of MDBList's 1,000 a day (free tier), UTC days
    "lists.max_per_user": 200,
    "lists.max_items": 500,
}

# Keys whose value is a rate string, validated with parse_rate.
RATE_KEYS = frozenset(k for k in DEFAULTS if k.startswith("ratelimit."))

CACHE_TTL = 60
_UNITS = {"s": 1, "m": 60, "h": 3600}
_RATE = re.compile(r"^(\d+)/([smh])$")


def cache_key(key: str) -> str:
    return f"site-setting:v1:{key}"


def get_setting(key: str) -> Any:
    if key not in DEFAULTS:
        raise KeyError(key)
    ck = cache_key(key)
    try:
        cached = cache.get(ck)
    except Exception:
        cached = None
    if cached is not None:
        return cached["v"]
    from thelist.core.models import SiteSetting

    row = SiteSetting.objects.filter(key=key).values_list("value", flat=True).first()
    value = DEFAULTS[key] if row is None else row
    with contextlib.suppress(Exception):  # caching is best effort
        cache.set(ck, {"v": value}, CACHE_TTL)
    return value


def parse_rate(rate: str) -> tuple[int, int]:
    """``"30/m"`` -> ``(30, 60)``: that many requests per window of that many seconds."""
    match = _RATE.match(str(rate).strip())
    if not match or int(match.group(1)) < 1:
        raise ValueError(f"Invalid rate {rate!r}; use e.g. 30/m (units s, m, h).")
    return int(match.group(1)), _UNITS[match.group(2)]


def validate(key: str, value: Any) -> Any:
    """Coerce/validate an admin-entered value against the default's type."""
    if key not in DEFAULTS:
        raise ValueError(f"Unknown setting {key!r}.")
    default = DEFAULTS[key]
    if isinstance(default, int):
        minimum = 0 if key == "catalog.changes_feed_min_movies" else 1
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            msg = (
                "Enter a whole number of 0 or more."
                if minimum == 0
                else "Enter a whole number of 1 or more."
            )
            raise ValueError(msg)
        return value
    if not isinstance(value, str):
        raise ValueError("Enter text.")
    if key in RATE_KEYS:
        parse_rate(value)
    if key == "streaming.default_region":
        from thelist.catalog.regions import REGIONS

        value = value.strip().upper()
        if value not in REGIONS:
            raise ValueError("Enter a two-letter country code TMDB has streaming data for.")
    return value
