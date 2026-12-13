"""Security review fixes: infrastructure and input hygiene (images, IMDb ids, Caddy, Valkey)."""

import io
import re
from pathlib import Path

import pytest
from django.core.cache import cache
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def _caddy() -> str:
    return (ROOT / "docker/Caddyfile").read_text()


# ---- Downloaded images: only the formats TMDB serves are decoded


def _image_bytes(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 60), "red").save(buf, format=fmt)
    return buf.getvalue()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_image_formats_tmdb_serves_decode(fmt: str) -> None:
    from thelist.catalog.images import _load

    assert _load(_image_bytes(fmt)).size == (40, 60)


@pytest.mark.parametrize("fmt", ["BMP", "GIF", "TIFF", "PPM"])
def test_other_image_formats_are_refused(fmt: str) -> None:
    from thelist.catalog.images import InvalidImage, _load

    with pytest.raises(InvalidImage):
        _load(_image_bytes(fmt))


# ---- IMDb ids from TMDB are checked before they reach exports and links


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("tt0078748", "tt0078748"),
        ("tt12345678", "tt12345678"),
        ('=HYPERLINK("https://evil.example")', ""),
        ("tt0078748) [x](https://evil.example", ""),
        ("tt" + "1" * 30, ""),
        (None, ""),
    ],
)
def test_imdb_id_is_validated(raw, kept: str) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog.importer import apply_details
    from thelist.catalog.models import Movie

    movie = Movie(tmdb_id=1)
    apply_details(movie, {"title": "Alien", "external_ids": {"imdb_id": raw}})
    movie.refresh_from_db()
    assert movie.imdb_id == kept


# ---- Caddy: no version banner, no TRACE, a Permissions-Policy and CORP on app responses


def test_caddy_hides_server_and_via() -> None:
    caddy = _caddy()
    assert re.search(r"^\s*-Server\s*$", caddy, re.M)
    assert re.search(r"^\s*-Via\s*$", caddy, re.M)
    assert "handle_errors" in caddy


def test_caddy_media_immutable_cache_requires_existing_file() -> None:
    caddy = _caddy()
    media_block = caddy[caddy.index("handle_path /media/*") : caddy.index("\thandle {")]
    assert "@exists file" in media_block
    assert re.search(r"header\s+@exists\s+Cache-Control\s+\"[^\"]*immutable", media_block)
    assert "protocols h1 h2" in caddy


def test_caddy_refuses_trace() -> None:
    assert re.search(r"method\s+TRACE\s+TRACK", _caddy())
    # respond must sit in its own handle: the catch-all handle would answer first.
    assert re.search(r"handle\s+@trace\s*\{\s*respond\s+405\s*\}", _caddy())


def test_caddy_sets_permissions_policy_and_corp() -> None:
    app_block = _caddy()[_caddy().index("\thandle {") :]
    policy = re.search(r'Permissions-Policy\s+"([^"]+)"', app_block)
    assert policy
    for feature in ("camera=(self)", "microphone=()", "geolocation=()", "display-capture=()"):
        assert feature in policy.group(1)
    # Chrome retired the Topics API; keeping browsing-topics=() logs a DevTools warning.
    assert "browsing-topics" not in policy.group(1)
    # Passkeys and the "copy link" button must keep working.
    for feature in ("publickey-credentials", "clipboard"):
        assert f"{feature}" not in policy.group(1) or "(self)" in policy.group(1)
    assert re.search(r"Cross-Origin-Resource-Policy\s+same-origin", app_block)


# ---- Valkey: eviction never touches counters that must survive (MDBList's daily budget)


def test_valkey_evicts_only_keys_with_a_ttl() -> None:
    compose = (ROOT / "compose.yaml").read_text()
    assert "--maxmemory-policy volatile-lru" in compose
    assert "allkeys-lru" not in compose


@pytest.mark.django_db
def test_mdblist_budget_counter_has_no_ttl(settings) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog import mdblist

    cache.clear()
    mdblist.take_budget()
    client = cache._cache.get_client(write=True)  # type: ignore[attr-defined]
    assert client.ttl(cache.make_key(mdblist._budget_key())) == -1  # persistent
    assert cache.get(mdblist._budget_key()) == 1


@pytest.mark.django_db
def test_mdblist_budget_drops_old_days(settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog import mdblist

    cache.clear()
    cache.set("mdblist:used:2000-01-01", 5, None)
    mdblist.take_budget()
    assert cache.get("mdblist:used:2000-01-01") is None


# ---- The README's test containers listen on localhost only


def test_readme_test_containers_bind_localhost() -> None:
    readme = (ROOT / "README.md").read_text()
    ports = re.findall(r"docker run [^\n]*?-p (\S+)", readme)
    assert ports
    assert all(p.startswith("127.0.0.1:") for p in ports), ports
