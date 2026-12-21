"""Turn TMDB movie payloads into Movie and Poster rows (spec §10 "Adding a movie")."""

import re
from datetime import date
from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone

from thelist.catalog import tmdb
from thelist.catalog.models import Movie, Poster, WatchProvider


class AdultTitleRejected(Exception):
    """TMDB flags the title as adult; thelist.video never stores or shows those."""


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except TypeError, ValueError:
        return None


def _pos_int(value: Any) -> int | None:
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_DB_INT
    return value if ok else None


def _float(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    n = float(value)
    return n if 0 <= n <= 100 else 0.0


def _text(value: Any, max_length: int) -> str:
    return value[:max_length] if isinstance(value, str) else ""


def _poster_fields(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "language": _text(p.get("iso_639_1"), 10),
        "width": _pos_int(p.get("width")),
        "height": _pos_int(p.get("height")),
        "vote_average": _float(p.get("vote_average")),
        "tmdb_removed": False,
    }


OFFER_TYPES = ("flatrate", "free", "ads", "rent", "buy")
REGION_RE = re.compile(r"[A-Z]{2}")
MAX_DB_INT = 2**31 - 1
MAX_LOGO_PATH = 100  # WatchProvider.logo_path max_length
MAX_POSTER_PATH = 200  # Poster.file_path max_length


def _watch_providers(
    raw: Any,
) -> tuple[dict[str, dict[str, Any]], dict[int, tuple[str, str]]]:
    """TMDB's ``watch/providers`` trimmed to provider ids per country and offer type.

    Also returns ``{provider_id: (name, logo_path)}``; an unusable logo path becomes "".
    Malformed parts are skipped.
    """
    results = raw.get("results") if isinstance(raw, dict) else None
    offers: dict[str, dict[str, Any]] = {}
    providers: dict[int, tuple[str, str]] = {}
    if not isinstance(results, dict):
        return offers, providers
    for region, entry in results.items():
        if (
            not isinstance(region, str)
            or not REGION_RE.fullmatch(region)
            or not isinstance(entry, dict)
        ):
            continue
        trimmed: dict[str, Any] = {}  # TMDB's watch link is rebuilt from the id
        for kind in OFFER_TYPES:
            listed = entry.get(kind)
            rows = [o for o in listed if isinstance(o, dict)] if isinstance(listed, list) else []
            ids: list[int] = []
            for offer in sorted(rows, key=_priority):
                pid, name = offer.get("provider_id"), offer.get("provider_name")
                if not isinstance(pid, int) or isinstance(pid, bool) or pid in ids:
                    continue
                if not 0 < pid <= MAX_DB_INT:
                    continue
                if not isinstance(name, str) or not name.strip():
                    continue
                logo = offer.get("logo_path")
                valid = (
                    isinstance(logo, str)
                    and len(logo) <= MAX_LOGO_PATH
                    and tmdb.IMAGE_PATH_RE.fullmatch(logo)
                )
                prev_logo = providers[pid][1] if pid in providers else ""
                providers[pid] = (name.strip()[:100], logo if valid else prev_logo)  # type: ignore[assignment]
                ids.append(pid)
            trimmed[kind] = ids
        offers[region] = trimmed
    return offers, providers


def _priority(offer: dict[str, Any]) -> int:
    value = offer.get("display_priority")
    return value if isinstance(value, int) and not isinstance(value, bool) else 10_000


def _sync_providers(providers: dict[int, tuple[str, str]]) -> None:
    """Upsert providers; queue a logo download for new or changed logos."""
    from thelist.catalog.tasks import queue_provider_logo  # tasks imports us

    existing = WatchProvider.objects.in_bulk(list(providers))
    to_create: list[WatchProvider] = []
    to_queue: list[int] = []
    now = timezone.now()
    for pid, (name, logo_path) in providers.items():
        current = existing.get(pid)
        if current is None:
            to_create.append(WatchProvider(provider_id=pid, name=name, logo_path=logo_path))
            if logo_path:
                to_queue.append(pid)
            continue
        fields: dict[str, Any] = {}
        if current.name != name:
            fields["name"] = name
        if logo_path and current.logo_path != logo_path:
            fields.update(logo_path=logo_path, status=WatchProvider.Status.PENDING)
        if fields:
            fields["updated_at"] = now
            WatchProvider.objects.filter(pk=pid).update(**fields)
            if "logo_path" in fields:
                to_queue.append(pid)
    if to_create:
        # Another import may create a row at the same moment: never fail on that.
        WatchProvider.objects.bulk_create(to_create, ignore_conflicts=True)
    for pid in to_queue:
        queue_provider_logo(pid)


# IMDb ids are "tt" and 7 to 10 digits. Anything else from TMDB would end up in CSV
# exports (formula injection) and Markdown links, so it is dropped.
IMDB_ID_RE = re.compile(r"tt[0-9]{7,10}")


def _imdb_id(value: object) -> str:
    return value if isinstance(value, str) and IMDB_ID_RE.fullmatch(value) else ""


# TMDB's data is user-edited: anything outside these shapes is dropped, not saved (a
# negative runtime would fail the save; a genre that isn't a dict would raise).
MAX_RUNTIME = 10_000  # minutes; the longest films run about 14,400, none we'd list


def _runtime(value: object) -> int | None:
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_RUNTIME
    return value if ok else None  # type: ignore[return-value]


def _genres(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    names = (g.get("name") for g in value if isinstance(g, dict))
    return [n[:100] for n in names if isinstance(n, str) and n]


def apply_details(movie: Movie, data: dict[str, Any]) -> list[Poster]:
    """Copy a TMDB movie payload onto ``movie`` (saving it) and sync its posters.

    Posters no longer listed by TMDB are marked ``tmdb_removed``, never deleted (lists
    may use them). Returns the posters that still need downloading: the default one,
    if it isn't ready.
    """
    movie.title = (
        _text(data.get("title"), 500)
        or _text(data.get("original_title"), 500)
        or f"TMDB {movie.tmdb_id}"
    )
    movie.original_title = _text(data.get("original_title"), 500)
    movie.release_date = _date(data.get("release_date"))
    overview = data.get("overview")
    movie.overview = overview if isinstance(overview, str) else ""
    movie.runtime = _runtime(data.get("runtime"))
    movie.genres = _genres(data.get("genres"))
    movie.tagline = _text(data.get("tagline"), 1000)
    ext = data.get("external_ids")
    ext_imdb = ext.get("imdb_id") if isinstance(ext, dict) else None
    movie.imdb_id = _imdb_id(ext_imdb or data.get("imdb_id"))
    movie.is_adult = bool(data.get("adult"))
    offers, providers = _watch_providers(data.pop("watch/providers", None))
    movie.watch_providers = offers
    movie.raw = data
    movie.last_synced_at = timezone.now()
    movie.save()

    raw_images = data.get("images")
    listed = raw_images.get("posters") if isinstance(raw_images, dict) else None
    seen: set[str] = set()
    for p in listed if isinstance(listed, list) else []:
        if not isinstance(p, dict):
            continue
        fp = p.get("file_path")
        if isinstance(fp, str) and len(fp) <= MAX_POSTER_PATH and tmdb.IMAGE_PATH_RE.fullmatch(fp):
            Poster.objects.update_or_create(movie=movie, file_path=fp, defaults=_poster_fields(p))
            seen.add(fp)
    raw_default = data.get("poster_path")
    default_path = (
        raw_default
        if isinstance(raw_default, str)
        and len(raw_default) <= MAX_POSTER_PATH
        and tmdb.IMAGE_PATH_RE.fullmatch(raw_default)
        else None
    )
    if default_path and default_path not in seen:
        Poster.objects.update_or_create(
            movie=movie, file_path=default_path, defaults={"tmdb_removed": False}
        )
        seen.add(default_path)
    movie.posters.exclude(file_path__in=seen).update(tmdb_removed=True)
    _sync_providers(providers)

    default = movie.posters.get(file_path=default_path) if default_path else None
    if movie.default_poster_id != (default.pk if default else None):
        movie.default_poster = default
        movie.save(update_fields=["default_poster"])
    if movie.is_adult:  # hidden everywhere: don't fetch or store its images
        return []
    return [default] if default and default.status != Poster.Status.READY else []


def enqueue_downloads(posters: list[Poster]) -> None:
    from thelist.catalog.tasks import queue_download

    for poster in posters:
        queue_download(poster.pk)


def import_movie(tmdb_id: int, *, client: tmdb.TmdbClient | None = None) -> Movie:
    """Return the cached Movie, fetching it from TMDB first if needed.

    Raises AdultTitleRejected or tmdb.TmdbError. A failed fetch writes nothing.
    """
    if not 0 < tmdb_id <= MAX_DB_INT:
        raise tmdb.TmdbNotFound("Invalid TMDB id")
    existing = Movie.objects.filter(tmdb_id=tmdb_id).first()
    if existing is None:
        data = (client or tmdb.get_client(interactive=True, source="import_movie")).movie(tmdb_id)
        if data.get("adult"):
            raise AdultTitleRejected(tmdb_id)
        try:
            with transaction.atomic():
                movie = Movie(tmdb_id=tmdb_id)
                enqueue_downloads(apply_details(movie, data))
                from thelist.catalog.tasks import queue_mdblist_sync  # tasks imports us

                queue_mdblist_sync()
                return movie
        except IntegrityError:
            # Someone imported it while we were fetching: use theirs.
            existing = Movie.objects.get(tmdb_id=tmdb_id)
    if existing.is_adult:
        raise AdultTitleRejected(tmdb_id)
    return existing
