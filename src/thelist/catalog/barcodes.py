"""Physical media barcode (UPC/EAN/GTIN) lookup via local cache, Disq GraphQL API, and UPCitemdb."""

from __future__ import annotations

import contextlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
from django.conf import settings
from django.core.cache import cache

from thelist.catalog import search as catalog_search
from thelist.catalog import tmdb
from thelist.catalog.models import BarcodeMapping, Movie
from thelist.catalog.tasks import queue_thumbs
from thelist.core.params import parse_tmdb_id

logger = logging.getLogger(__name__)

UPCITEMDB_URL = "https://api.upcitemdb.com/prod/trial/lookup"
HTTP_TIMEOUT = 6.0
MAX_JSON_BYTES = 256 * 1024  # 256 KB cap on upstream barcode API responses
CACHE_PREFIX = "barcode:v1:"
CACHE_TTL = 24 * 3600  # 24 hours
USER_AGENT = "thelist.video (+https://thelist.video)"

_BARCODE_RE = re.compile(r"^[0-9]{8,14}$")
_YEAR_RE = re.compile(r"\b(19[0-9]{2}|20[0-9]{2})\b")
_IMDB_RE = re.compile(r"^tt[0-9]{6,10}$")

# Linear-time patterns for retail format & edition detection.
_FMT_4K_RE = re.compile(r"\b(4k|uhd|ultra\s+hd|2160p)\b", re.IGNORECASE)
_FMT_BLURAY_RE = re.compile(r"\b(blu[\s-]?ray|bd|1080p)\b", re.IGNORECASE)
_FMT_LASERDISC_RE = re.compile(r"\blaser[\s-]?disc\b", re.IGNORECASE)
_FMT_VHS_RE = re.compile(r"\bvhs\b", re.IGNORECASE)
_FMT_DVD_RE = re.compile(r"\b(dvd|480p|576p)\b", re.IGNORECASE)
_STEELBOOK_RE = re.compile(r"\bsteel[\s-]?book\b", re.IGNORECASE)
_COLLECTORS_RE = re.compile(
    r"\b(collector'?s|limited\s+edition|special\s+edition|criterion|"
    r"arrow\s+video|shout\s+factory|anniversary\s+edition|deluxe\s+edition|"
    r"ultimate\s+edition|box\s+set)\b",
    re.IGNORECASE,
)

# Strip retail suffix tags when deriving a clean title for TMDB search.
_BRACKETED_RE = re.compile(r"\[[^\[\]]{1,80}\]|\([^\(\)]{1,80}\)")
_TRAILING_NOISE_RE = re.compile(
    r"(?i)(?:\s*[-\u2013\u2014:/|]\s*|\s+)"
    r"(?:4k|uhd|ultra\s+hd|blu[\s-]?ray|dvd|vhs|laser[\s-]?disc|digital|"
    r"steel[\s-]?book|criterion|collector'?s|limited|special|anniversary|"
    r"deluxe|ultimate|widescreen|fullscreen|remastered|edition|combo\s+pack|disc\s+set).*$"
)

_DISQ_QUERY = """
query ProductLookup($query: ProductLookupQuery!) {
  lookup(query: $query) {
    sid
    gtin
    ean
    name
    releaseDate
    titles {
      creativeWork {
        name
        type
        tmdbId
        imdbId
      }
    }
    media {
      titles {
        videoTracks {
          resolution
        }
      }
    }
  }
}
""".strip()


@dataclass(frozen=True)
class ParsedEdition:
    format: str
    is_steelbook: bool
    is_collectors: bool
    clean_title: str
    year: int | None


@dataclass
class BarcodeLookupResult:
    barcode: str
    found: bool = False
    source: str = ""
    product_title: str = ""
    detected_format: str = ""
    is_steelbook: bool = False
    is_collectors: bool = False
    candidates: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""


def _http_transport() -> httpx.BaseTransport | None:
    """Seam for tests to inject httpx.MockTransport without monkeypatching httpx globals."""
    return None


def _is_valid_gs1_check_digit(digits: str) -> bool:
    """Verify GS1 mod-10 check digit for standard EAN-8 / UPC-A / EAN-13 / GTIN-14 codes."""
    if len(digits) not in (8, 12, 13, 14):
        return False
    body = digits[:-1]
    check = int(digits[-1])
    total = 0
    for idx, ch in enumerate(reversed(body)):
        total += int(ch) * (3 if idx % 2 == 0 else 1)
    expected = (10 - (total % 10)) % 10
    return check == expected


def normalize_barcode(raw: str) -> str | None:
    """Clean and validate a retail UPC/EAN/GTIN barcode; return digits or None."""
    cleaned = re.sub(r"[\s-]+", "", (raw or "").strip())
    if not _BARCODE_RE.fullmatch(cleaned):
        return None
    if not _is_valid_gs1_check_digit(cleaned):
        return None
    return cleaned


def barcode_variants(code: str) -> list[str]:
    """Equivalent GTIN forms (e.g. 12-digit UPC-A and its 0-prefixed 13-digit EAN-13)."""
    variants = [code]
    if len(code) == 12:
        variants.append("0" + code)
    elif len(code) == 13 and code.startswith("0"):
        variants.append(code[1:])
    elif len(code) == 14 and code.startswith("0"):
        variants.append(code[1:])
        if code.startswith("00"):
            variants.append(code[2:])
    return variants


def infer_edition_from_text(title: str, *, resolution: str = "") -> ParsedEdition:
    """Infer physical format, edition flags, clean movie title, and year from a retail title."""
    combined = f"{title} {resolution}".strip()
    if _FMT_4K_RE.search(combined):
        fmt = "4k_uhd"
    elif _FMT_BLURAY_RE.search(combined):
        fmt = "bluray"
    elif _FMT_LASERDISC_RE.search(combined):
        fmt = "laserdisc"
    elif _FMT_VHS_RE.search(combined):
        fmt = "vhs"
    elif _FMT_DVD_RE.search(combined):
        fmt = "dvd"
    else:
        fmt = ""

    is_steelbook = bool(_STEELBOOK_RE.search(combined))
    is_collectors = bool(_COLLECTORS_RE.search(combined))

    year: int | None = None
    for bracket_match in _BRACKETED_RE.finditer(title):
        ym = _YEAR_RE.search(bracket_match.group(0))
        if ym:
            year = int(ym.group(1))
            break

    # Strip bracketed retail metadata ([DVD], (Blu-ray, 1986), [Steelbook]) and trailing noise.
    clean = _BRACKETED_RE.sub(" ", title)
    clean = _TRAILING_NOISE_RE.sub("", clean)
    clean = " ".join(clean.split()).strip(" -\u2013\u2014:/|,")
    if not clean:
        clean = " ".join(title.split())[:120]

    return ParsedEdition(
        format=fmt,
        is_steelbook=is_steelbook,
        is_collectors=is_collectors,
        clean_title=clean,
        year=year,
    )


def _read_bounded_json(response: httpx.Response) -> dict[str, Any] | None:
    chunks = bytearray()
    for part in response.iter_bytes():
        chunks.extend(part)
        if len(chunks) > MAX_JSON_BYTES:
            return None
    try:
        parsed = httpx.Response(200, content=bytes(chunks)).json()
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _query_disq(barcode: str) -> dict[str, Any] | None:
    """Query Disq Product GraphQL API if DISQ_API_KEY is configured."""
    api_key = getattr(settings, "DISQ_API_KEY", "") or ""
    if not api_key:
        return None
    url = getattr(settings, "DISQ_API_URL", "https://disq-product-api.p.rapidapi.com/graphql")
    host = getattr(settings, "DISQ_API_HOST", "disq-product-api.p.rapidapi.com")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "X-RapidAPI-Key": api_key,
        "X-RapidAPI-Host": host,
    }
    payload = {"query": _DISQ_QUERY, "variables": {"query": {"value": barcode}}}
    try:
        with (
            httpx.Client(
                timeout=HTTP_TIMEOUT,
                transport=_http_transport(),
                follow_redirects=False,
            ) as client,
            client.stream("POST", url, json=payload, headers=headers) as resp,
        ):
            if resp.status_code != 200:
                logger.warning("Disq API returned HTTP %s", resp.status_code)
                return None
            data = _read_bounded_json(resp)
    except httpx.HTTPError as exc:
        logger.warning("Disq API request failed: %s", type(exc).__name__)
        return None

    if not data:
        return None
    if data.get("errors") and not (data.get("data") or {}).get("lookup"):
        first_err = data["errors"][0] if isinstance(data["errors"], list) else {}
        msg = first_err.get("message") if isinstance(first_err, dict) else "GraphQL error"
        logger.warning("Disq API GraphQL error: %s", str(msg)[:200])
        return None
    product = (data.get("data") or {}).get("lookup")
    if not isinstance(product, dict):
        return None

    product_name = str(product.get("name") or "").strip()
    tmdb_id: int | None = None
    imdb_id = ""
    movie_title = ""
    release_year: int | None = None
    resolutions: list[str] = []

    raw_release = product.get("releaseDate")
    if isinstance(raw_release, str):
        ym = _YEAR_RE.search(raw_release)
        if ym:
            release_year = int(ym.group(1))

    raw_media = product.get("media") or []
    if isinstance(raw_media, list):
        for medium in raw_media:
            if not isinstance(medium, dict):
                continue
            for mtitle in medium.get("titles") or []:
                if not isinstance(mtitle, dict):
                    continue
                for vt in mtitle.get("videoTracks") or []:
                    if isinstance(vt, dict) and vt.get("resolution"):
                        resolutions.append(str(vt["resolution"]))

    raw_titles = product.get("titles") or []
    if isinstance(raw_titles, list):
        for title_obj in raw_titles:
            if not isinstance(title_obj, dict):
                continue
            for vt in title_obj.get("videoTracks") or []:
                if isinstance(vt, dict) and vt.get("resolution"):
                    resolutions.append(str(vt["resolution"]))
            cw = title_obj.get("creativeWork")
            if not isinstance(cw, dict):
                continue
            cw_type = str(cw.get("type") or "").lower()
            if cw_type and cw_type != "movie":
                continue
            if tmdb_id is None and cw.get("tmdbId") is not None:
                tmdb_id = parse_tmdb_id(str(cw["tmdbId"]).strip())
            if not imdb_id and isinstance(cw.get("imdbId"), str):
                cand = cw["imdbId"].strip().lower()
                if _IMDB_RE.fullmatch(cand):
                    imdb_id = cand
            if not movie_title and cw.get("name"):
                movie_title = str(cw["name"]).strip()
            if isinstance(cw.get("releaseYear"), int):
                release_year = cw["releaseYear"]
            if tmdb_id is not None:
                break

    if not product_name and not movie_title and tmdb_id is None and not imdb_id:
        return None

    parsed = infer_edition_from_text(product_name or movie_title, resolution=" ".join(resolutions))
    return {
        "source": "disq",
        "product_title": product_name or movie_title,
        "clean_title": movie_title or parsed.clean_title,
        "year": release_year or parsed.year,
        "tmdb_id": tmdb_id,
        "imdb_id": imdb_id,
        "format": parsed.format,
        "is_steelbook": parsed.is_steelbook,
        "is_collectors": parsed.is_collectors,
    }


def _query_upcitemdb(barcode: str) -> dict[str, Any] | None:
    """Query keyless UPCitemdb trial endpoint as automatic fallback."""
    if not getattr(settings, "UPCITEMDB_ENABLED", True):
        return None
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    try:
        with (
            httpx.Client(
                timeout=HTTP_TIMEOUT,
                transport=_http_transport(),
                follow_redirects=False,
            ) as client,
            client.stream("GET", UPCITEMDB_URL, params={"upc": barcode}, headers=headers) as resp,
        ):
            if resp.status_code != 200:
                logger.warning("UPCitemdb returned HTTP %s", resp.status_code)
                return None
            data = _read_bounded_json(resp)
    except httpx.HTTPError as exc:
        logger.warning("UPCitemdb request failed: %s", type(exc).__name__)
        return None

    if not data:
        return None
    items = data.get("items") or []
    if not isinstance(items, list) or not items:
        return None
    first = items[0]
    if not isinstance(first, dict):
        return None
    title = str(first.get("title") or "").strip()
    if not title:
        return None
    parsed = infer_edition_from_text(title)
    return {
        "source": "upcitemdb",
        "product_title": title,
        "clean_title": parsed.clean_title,
        "year": parsed.year,
        "tmdb_id": None,
        "imdb_id": "",
        "format": parsed.format,
        "is_steelbook": parsed.is_steelbook,
        "is_collectors": parsed.is_collectors,
    }


def _movie_to_candidate(movie: Movie) -> dict[str, Any]:
    return {
        "tmdb_id": movie.tmdb_id,
        "title": movie.title,
        "year": str(movie.release_date.year) if movie.release_date else "",
        "movie": movie,
        "poster": movie.default_poster,
        "poster_path": "",
        "overview": movie.overview or "",
    }


def _tmdb_id_to_candidate(tmdb_id: int) -> dict[str, Any] | None:
    existing = (
        Movie.objects.visible().select_related("default_poster").filter(tmdb_id=tmdb_id).first()
    )
    if existing is not None:
        return _movie_to_candidate(existing)
    try:
        data = tmdb.get_client(interactive=True, source="barcode_lookup").movie(tmdb_id)
    except tmdb.TmdbError:
        return None
    if not isinstance(data, dict) or data.get("adult"):
        return None
    title = str(data.get("title") or "").strip()
    if not title:
        return None
    release_date = str(data.get("release_date") or "")
    poster_path = str(data.get("poster_path") or "")
    year_val = (
        int(release_date[:4]) if len(release_date) >= 4 and release_date[:4].isdigit() else None
    )
    hit = catalog_search.SearchResult(
        tmdb_id=tmdb_id,
        title=title,
        year=year_val,
        movie=None,
        poster_path=poster_path,
    )
    queue_thumbs([hit])
    return {
        "tmdb_id": hit.tmdb_id,
        "title": hit.title,
        "year": str(hit.year) if hit.year else "",
        "movie": None,
        "poster": None,
        "poster_path": hit.poster_path,
        "overview": str(data.get("overview") or ""),
    }


def _search_tmdb_candidates(title: str, year: int | None = None) -> list[dict[str, Any]]:
    if not title:
        return []
    try:
        hits = catalog_search.search_movies(title)
    except tmdb.TmdbError:
        return []
    queue_thumbs(hits)
    candidates = [
        {
            "tmdb_id": h.tmdb_id,
            "title": h.title,
            "year": str(h.year) if h.year else "",
            "movie": h.movie,
            "poster": h.movie.default_poster if h.movie else None,
            "poster_path": h.poster_path,
            "overview": "",
        }
        for h in hits[:8]
    ]
    if year is not None:
        yr = str(year)
        candidates.sort(key=lambda c: 0 if c["year"] == yr else 1)
    return candidates


def lookup_barcode(raw_barcode: str) -> BarcodeLookupResult:
    """Resolve a retail UPC/EAN/GTIN barcode into candidate TMDB movie(s) + inferred format."""
    code = normalize_barcode(raw_barcode)
    if code is None:
        return BarcodeLookupResult(
            barcode=raw_barcode.strip(),
            found=False,
            error="Enter a valid 8-, 12-, 13-, or 14-digit UPC/EAN barcode.",
        )

    # 1. Local Postgres BarcodeMapping cache (instant, 0 external API calls).
    mapping = (
        BarcodeMapping.objects.select_related("movie__default_poster")
        .filter(barcode__in=barcode_variants(code), movie__isnull=False, movie__is_adult=False)
        .first()
    )
    if mapping is not None and mapping.movie is not None:
        return BarcodeLookupResult(
            barcode=code,
            found=True,
            source="cache",
            product_title=mapping.product_title or mapping.movie.title,
            detected_format=mapping.detected_format,
            is_steelbook=mapping.is_steelbook,
            is_collectors=mapping.is_collectors,
            candidates=[_movie_to_candidate(mapping.movie)],
        )

    # 2. Valkey 24h upstream cache -> Disq GraphQL primary -> UPCitemdb fallback.
    cache_key = f"{CACHE_PREFIX}{code}"
    upstream: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            upstream = cached

    if upstream is None:
        upstream = _query_disq(code) or _query_upcitemdb(code)
        if upstream is not None:
            with contextlib.suppress(Exception):
                cache.set(cache_key, upstream, CACHE_TTL)

    if upstream is None:
        return BarcodeLookupResult(barcode=code, found=False)

    # 3. Resolve to TMDB candidate(s).
    candidates: list[dict[str, Any]] = []
    tmdb_id = upstream.get("tmdb_id")
    imdb_id = str(upstream.get("imdb_id") or "")

    if isinstance(tmdb_id, int):
        cand = _tmdb_id_to_candidate(tmdb_id)
        if cand is not None:
            candidates = [cand]
    if not candidates and imdb_id:
        with contextlib.suppress(tmdb.TmdbError):
            resolved_id = tmdb.get_client(
                interactive=True, source="barcode_lookup"
            ).find_by_imdb_id(imdb_id)
            if resolved_id is not None:
                cand = _tmdb_id_to_candidate(resolved_id)
                if cand is not None:
                    candidates = [cand]
    if not candidates:
        candidates = _search_tmdb_candidates(
            str(upstream.get("clean_title") or ""),
            year=upstream.get("year") if isinstance(upstream.get("year"), int) else None,
        )

    return BarcodeLookupResult(
        barcode=code,
        found=True,
        source=str(upstream.get("source") or ""),
        product_title=str(upstream.get("product_title") or ""),
        detected_format=str(upstream.get("format") or ""),
        is_steelbook=bool(upstream.get("is_steelbook")),
        is_collectors=bool(upstream.get("is_collectors")),
        candidates=candidates,
    )


def record_barcode_mapping(
    raw_barcode: str,
    movie: Movie,
    *,
    detected_format: str = "",
    is_steelbook: bool = False,
    is_collectors: bool = False,
    product_title: str = "",
    source: str = "user",
) -> BarcodeMapping | None:
    """Persist a user-confirmed barcode -> Movie mapping so future scans are instant."""
    code = normalize_barcode(raw_barcode)
    if code is None:
        return None
    mapping, _ = BarcodeMapping.objects.update_or_create(
        barcode=code,
        defaults={
            "movie": movie,
            "detected_format": detected_format[:16],
            "is_steelbook": is_steelbook,
            "is_collectors": is_collectors,
            "product_title": product_title.strip()[:255],
            "source": source[:20],
        },
    )
    return mapping
