"""Tests for direct collection add (no list needed), barcode lookup (Disq + UPCitemdb),
and camera barcode scanner assets/CSP guardrails."""

from pathlib import Path

import httpx
import pytest
from django.core.cache import cache
from django.urls import reverse

from thelist.catalog import barcodes
from thelist.catalog import search as catalog_search
from thelist.catalog.models import BarcodeMapping
from thelist.lists.models import MovieList, OwnedCopy

pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


# ---- GS1 barcode validation & retail title/format inference


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("883929107155", "883929107155"),  # valid UPC-A (12 digits)
        ("883929-10715-5", "883929107155"),  # hyphens stripped
        (" 5051892217637 ", "5051892217637"),  # valid EAN-13 (13 digits)
        ("00883929107155", "00883929107155"),  # valid GTIN-14
        ("96385074", "96385074"),  # valid EAN-8
        ("883929107156", None),  # bad check digit
        ("12345", None),  # too short
        ("abc883929107155", None),  # non-digits
        ("", None),
    ],
)
def test_normalize_barcode_validates_gs1_check_digit(raw: str, expected: str | None) -> None:
    assert barcodes.normalize_barcode(raw) == expected


@pytest.mark.parametrize(
    ("title", "resolution", "fmt", "steelbook", "collectors", "clean_title", "year"),
    [
        (
            "The Matrix [4K Ultra HD + Blu-ray] [Steelbook]",
            "",
            OwnedCopy.Format.UHD_4K,
            True,
            False,
            "The Matrix",
            None,
        ),
        (
            "GONE WITH THE WIND [DVD] [SPECIAL EDITION]",
            "",
            OwnedCopy.Format.DVD,
            False,
            True,
            "GONE WITH THE WIND",
            None,
        ),
        (
            "Bullitt (dvd 2018)",
            "",
            OwnedCopy.Format.DVD,
            False,
            False,
            "Bullitt",
            2018,
        ),
        (
            "Blade Runner 2049 - Criterion Collector's Edition",
            "2160p",
            OwnedCopy.Format.UHD_4K,
            False,
            True,
            "Blade Runner 2049",
            None,
        ),
        (
            "Aliens (Blu-ray, 1986)",
            "",
            OwnedCopy.Format.BLURAY,
            False,
            False,
            "Aliens",
            1986,
        ),
    ],
)
def test_infer_edition_from_retail_title(
    title: str,
    resolution: str,
    fmt: str,
    steelbook: bool,
    collectors: bool,
    clean_title: str,
    year: int | None,
) -> None:
    parsed = barcodes.infer_edition_from_text(title, resolution=resolution)
    assert parsed.format == fmt
    assert parsed.is_steelbook is steelbook
    assert parsed.is_collectors is collectors
    assert parsed.clean_title == clean_title
    assert parsed.year == year


# ---- Disq GraphQL API primary + UPCitemdb fallback + local DB cache


def test_lookup_barcode_uses_disq_graphql_when_configured(
    settings, monkeypatch, make_movie
) -> None:  # type: ignore[no-untyped-def]
    settings.DISQ_API_KEY = "test-disq-key"
    settings.UPCITEMDB_ENABLED = False
    movie = make_movie(603, "The Matrix")

    seen: dict[str, object] = {}

    def fake_handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("X-RapidAPI-Key")
        seen["host"] = request.headers.get("X-RapidAPI-Host")
        return httpx.Response(
            200,
            json={
                "data": {
                    "lookup": {
                        "sid": "prod-1",
                        "gtin": "05051892217637",
                        "ean": "5051892217637",
                        "name": "The Matrix [4K UHD Steelbook]",
                        "releaseDate": "1999-03-31",
                        "titles": [
                            {
                                "creativeWork": {
                                    "name": "The Matrix",
                                    "originalName": "The Matrix",
                                    "type": "Movie",
                                    "tmdbId": "603",
                                    "imdbId": "tt0133093",
                                    "releaseYear": 1999,
                                },
                                "videoTracks": [{"resolution": "2160p"}],
                            }
                        ],
                    }
                }
            },
        )

    monkeypatch.setattr(barcodes, "_http_transport", lambda: httpx.MockTransport(fake_handler))
    result = barcodes.lookup_barcode("5051892217637")
    assert seen["key"] == "test-disq-key"
    assert result.found is True
    assert result.source == "disq"
    assert result.detected_format == OwnedCopy.Format.UHD_4K
    assert result.is_steelbook is True
    assert len(result.candidates) == 1
    assert result.candidates[0]["tmdb_id"] == movie.tmdb_id


def test_lookup_barcode_falls_back_to_upcitemdb_and_tmdb_search(settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings.DISQ_API_KEY = ""
    settings.UPCITEMDB_ENABLED = True

    def fake_upc(request: httpx.Request) -> httpx.Response:
        assert "883929107155" in str(request.url)
        return httpx.Response(
            200,
            json={
                "code": "OK",
                "total": 1,
                "items": [
                    {"ean": "0883929107155", "title": "Gone With the Wind [DVD] [Special Edition]"}
                ],
            },
        )

    monkeypatch.setattr(barcodes, "_http_transport", lambda: httpx.MockTransport(fake_upc))
    monkeypatch.setattr(
        barcodes,
        "_search_tmdb_candidates",
        lambda title, year=None: [
            {
                "tmdb_id": 770,
                "title": "Gone with the Wind",
                "year": "1939",
                "poster_path": "",
                "overview": "",
            }
        ],
    )

    result = barcodes.lookup_barcode("883929107155")
    assert result.found is True
    assert result.source == "upcitemdb"
    assert result.detected_format == OwnedCopy.Format.DVD
    assert result.is_collectors is True
    assert result.candidates[0]["tmdb_id"] == 770


def test_lookup_barcode_prefers_local_db_mapping_without_external_calls(
    settings, monkeypatch, make_movie
) -> None:  # type: ignore[no-untyped-def]
    settings.DISQ_API_KEY = "test-key"
    movie = make_movie(603, "The Matrix")
    BarcodeMapping.objects.create(
        barcode="5051892217637",
        movie=movie,
        product_title="The Matrix [4K UHD]",
        detected_format=OwnedCopy.Format.UHD_4K,
        is_steelbook=True,
        source="user",
    )

    def boom() -> None:
        raise AssertionError("cached BarcodeMapping must not call external HTTP APIs")

    monkeypatch.setattr(barcodes, "_http_transport", boom)
    result = barcodes.lookup_barcode("5051892217637")
    assert result.found is True
    assert result.source == "cache"
    assert result.detected_format == OwnedCopy.Format.UHD_4K
    assert result.is_steelbook is True
    assert result.candidates[0]["tmdb_id"] == 603


# ---- Direct add to /collection/ (without creating any list) + barcode views


def test_direct_add_to_collection_without_any_list_and_saves_barcode_mapping(
    client, user, make_movie, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    monkeypatch.setattr("thelist.lists.collection_views.import_movie", lambda tid: movie)
    monkeypatch.setattr("thelist.lists.collection_views.ensure_posters", lambda m: None)
    client.force_login(user)

    assert not MovieList.objects.filter(owner=user).exists()

    add_url = reverse("lists:collection_add")
    r = client.post(
        add_url,
        {
            "tmdb_id": str(movie.tmdb_id),
            "format": OwnedCopy.Format.UHD_4K,
            "is_steelbook": "1",
            "is_collectors": "1",
            "note": "Titans of Cult",
            "barcode": "5051892217637",
            "product_title": "The Matrix 4K Steelbook",
        },
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "no-store" in r.get("Cache-Control", "")
    assert "The Matrix" in r.content.decode()
    assert not MovieList.objects.filter(owner=user).exists()

    copy = OwnedCopy.objects.get(user=user, movie=movie, format=OwnedCopy.Format.UHD_4K)
    assert copy.is_steelbook is True
    assert copy.is_collectors is True
    assert copy.note == "Titans of Cult"

    mapping = BarcodeMapping.objects.get(barcode="5051892217637")
    assert mapping.movie == movie
    assert mapping.detected_format == OwnedCopy.Format.UHD_4K
    assert mapping.is_steelbook is True


def test_collection_search_and_barcode_endpoints_require_login_and_render_results(
    client, user, make_movie, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    OwnedCopy.objects.create(user=user, movie=movie, format=OwnedCopy.Format.BLURAY)

    # Anonymous requests redirect to login.
    assert client.get(reverse("lists:collection_search") + "?q=matrix").status_code == 302
    assert (
        client.get(reverse("lists:collection_barcode_lookup") + "?code=5051892217637").status_code
        == 302
    )

    client.force_login(user)

    monkeypatch.setattr(
        "thelist.lists.collection_views.search_movies",
        lambda q: [
            catalog_search.SearchResult(
                tmdb_id=603,
                title="The Matrix",
                year=1999,
                movie=movie,
                poster_path="",
            )
        ],
    )
    monkeypatch.setattr("thelist.lists.collection_views.queue_thumbs", lambda hits: None)

    r_search = client.get(
        reverse("lists:collection_search") + "?q=Matrix",
        headers={"HX-Request": "true"},
    )
    assert r_search.status_code == 200
    html_search = r_search.content.decode()
    assert "The Matrix" in html_search
    assert "Blu-ray" in html_search
    assert 'hx-target="this"' in html_search
    assert 'hx-swap="outerHTML"' in html_search

    # Invalid barcode returns friendly validation message (HTTP 200 so HTMX swaps it!).
    r_bad = client.get(
        reverse("lists:collection_barcode_lookup") + "?code=123",
        headers={"HX-Request": "true"},
    )
    assert r_bad.status_code == 200
    assert "valid" in r_bad.content.decode().lower()

    # Valid cached barcode renders candidate with pre-selected format and inline add target.
    BarcodeMapping.objects.create(
        barcode="5051892217637",
        movie=movie,
        product_title="The Matrix [4K UHD Steelbook]",
        detected_format=OwnedCopy.Format.UHD_4K,
        is_steelbook=True,
        source="disq",
    )
    r_ok = client.get(
        reverse("lists:collection_barcode_lookup") + "?code=5051892217637",
        headers={"HX-Request": "true"},
    )
    assert r_ok.status_code == 200
    html_ok = r_ok.content.decode()
    assert "The Matrix" in html_ok
    assert "5051892217637" in html_ok
    assert 'value="4k_uhd" selected' in html_ok
    assert 'hx-target="this"' in html_ok
    assert 'hx-swap="outerHTML"' in html_ok


def test_camera_scanner_assets_strict_csp_and_ios_android_markup(client, user) -> None:  # type: ignore[no-untyped-def]
    vendor = ROOT / "src/thelist/static/vendor/zxing.min.js"
    scanner_js = ROOT / "src/thelist/static/js/scanner.js"
    assert vendor.is_file()
    assert scanner_js.is_file()

    # Strict CSP: zero eval / new Function in self-hosted scanner JS & ZXing.
    for path in (vendor, scanner_js):
        src = path.read_text(encoding="utf-8", errors="replace")
        assert "eval(" not in src, path
        assert "new Function" not in src, path

    scanner_src = scanner_js.read_text(encoding="utf-8")
    assert "BarcodeDetector" in scanner_src
    assert "ZXing" in scanner_src
    assert "facingMode" in scanner_src
    assert "system" in scanner_src.lower()
    assert "OverconstrainedError" in scanner_src

    client.force_login(user)
    page = client.get(reverse("lists:collection")).content.decode()
    assert 'x-data="barcodeScanner"' in page
    assert "playsinline" in page
    assert "zxing.min.js" in page
    assert "scanner.js" in page
    # scanner.js must load BEFORE alpine-csp.min.js so x-data="barcodeScanner" is registered
    # before Alpine initializes the DOM.
    assert page.index("scanner.js") < page.index("alpine-csp.min.js")


def test_barcode_miss_fallback_renders_results_inline_and_add_feedback_is_oob(
    client, user, make_movie, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    monkeypatch.setattr("thelist.lists.collection_views.import_movie", lambda tid: movie)
    monkeypatch.setattr("thelist.lists.collection_views.ensure_posters", lambda m: None)
    monkeypatch.setattr(
        "thelist.lists.collection_views.barcodes.lookup_barcode",
        lambda code: barcodes.BarcodeLookupResult(barcode="883929107155", found=False),
    )
    client.force_login(user)

    r_miss = client.get(
        reverse("lists:collection_barcode_lookup") + "?code=883929107155",
        headers={"HX-Request": "true"},
    )
    assert r_miss.status_code == 200
    html_miss = r_miss.content.decode()
    assert 'id="collection-barcode-fallback-results"' in html_miss
    assert 'hx-target="#collection-barcode-fallback-results"' in html_miss

    r_add = client.post(
        reverse("lists:collection_add"),
        {"tmdb_id": "603", "format": OwnedCopy.Format.BLURAY},
        headers={"HX-Request": "true"},
    )
    assert r_add.status_code == 200
    html_add = r_add.content.decode()
    assert 'id="collection-add-feedback"' in html_add
    assert 'hx-swap-oob="innerHTML"' in html_add


def test_disq_lookup_parses_media_video_tracks_and_release_date(settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    settings.DISQ_API_KEY = "test-disq-key"
    settings.UPCITEMDB_ENABLED = False

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "lookup": {
                        "sid": "prod-2",
                        "gtin": "5051892217637",
                        "ean": "5051892217637",
                        "name": "The Matrix",
                        "releaseDate": "2018-05-22",
                        "titles": [
                            {
                                "creativeWork": {
                                    "name": "The Matrix",
                                    "type": "Movie",
                                    "tmdbId": 603,
                                    "imdbId": "tt0133093",
                                }
                            }
                        ],
                        "media": [
                            {
                                "titles": [
                                    {
                                        "videoTracks": [{"resolution": "2160p"}],
                                    }
                                ]
                            }
                        ],
                    }
                }
            },
        )

    monkeypatch.setattr(barcodes, "_http_transport", lambda: httpx.MockTransport(handler))
    res = barcodes._query_disq("5051892217637")
    assert res is not None
    assert res["tmdb_id"] == 603
    assert res["format"] == OwnedCopy.Format.UHD_4K
    assert res["year"] == 2018
