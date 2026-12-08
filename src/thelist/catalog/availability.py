"""'Where to watch': a movie's offers in one country, from stored TMDB data only."""

from typing import Any

from django.utils.translation import gettext_lazy as _

from thelist.catalog.importer import OFFER_TYPES
from thelist.catalog.models import Movie, WatchProvider
from thelist.catalog.regions import region_name

OFFER_LABELS = {
    "flatrate": _("Stream"),
    "free": _("Free"),
    "ads": _("With ads"),
    "rent": _("Rent"),
    "buy": _("Buy"),
}


def where_to_watch(movie: Movie, region: str) -> dict[str, Any] | None:
    """Offers for ``region``, grouped in OFFER_TYPES order; None if never fetched."""
    if movie.watch_providers is None:
        return None
    raw = movie.watch_providers.get(region) if isinstance(movie.watch_providers, dict) else None
    entry: dict[str, Any] = raw if isinstance(raw, dict) else {}
    lists = {kind: [i for i in entry.get(kind) or [] if isinstance(i, int)] for kind in OFFER_TYPES}
    known = WatchProvider.objects.in_bulk({i for ids in lists.values() for i in ids})
    groups = []
    for kind in OFFER_TYPES:
        shown = [known[i] for i in lists[kind] if i in known]
        if shown:
            groups.append({"key": kind, "label": OFFER_LABELS[kind], "providers": shown})
    link = entry.get("link")
    return {
        "region": region,
        "country": region_name(region),
        "link": link if isinstance(link, str) and link.startswith("https://") else "",
        "groups": groups,
        "as_of": movie.last_synced_at.date() if movie.last_synced_at else None,
    }
