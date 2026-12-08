"""Provider logos: downloaded once by the worker through TmdbClient, stored as PNG."""

import hashlib
import io
from types import SimpleNamespace

import pytest
from django.core.files.storage import default_storage
from PIL import Image

from thelist.catalog import images
from thelist.catalog.models import WatchProvider
from thelist.catalog.tasks import DOWNLOAD_RETRY, download_provider_logo
from thelist.catalog.tmdb import TmdbError

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings.MEDIA_ROOT = tmp_path


def _png(color: tuple[int, int, int, int] = (200, 10, 10, 255), size: int = 300) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), color).save(buf, "PNG")
    return buf.getvalue()


def _ctx(attempts: int):  # type: ignore[no-untyped-def]
    return SimpleNamespace(job=SimpleNamespace(attempts=attempts))


@pytest.fixture
def netflix() -> WatchProvider:
    return WatchProvider.objects.create(provider_id=8, name="Netflix", logo_path="/n.png")


def test_render_provider_logo_png_max_92() -> None:
    out = Image.open(io.BytesIO(images.render_provider_logo(_png(size=300))))
    assert out.format == "PNG" and max(out.size) == 92 and out.mode == "RGBA"
    with pytest.raises(images.InvalidImage):
        images.render_provider_logo(b"not an image")


def test_logo_downloaded_and_ready(netflix, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/t/p/w92/n.png", content=_png())
    download_provider_logo(provider_id=8)
    netflix.refresh_from_db()
    expected = hashlib.sha256(images.render_provider_logo(_png())).hexdigest()[:8]
    assert netflix.logo == f"providers/8-{expected}.png"
    assert default_storage.exists(netflix.logo)
    assert netflix.status == WatchProvider.Status.READY
    assert netflix.logo_url.startswith("/media/providers/8-")


def test_logo_change_replaces_file(netflix, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/t/p/w92/n.png", content=_png())
    download_provider_logo(provider_id=8)
    netflix.refresh_from_db()
    old = netflix.logo
    WatchProvider.objects.filter(pk=8).update(logo_path="/n2.png", status="pending")
    tmdb_mock.add("GET", "/t/p/w92/n2.png", content=_png((10, 200, 10, 255)))
    download_provider_logo(provider_id=8)
    netflix.refresh_from_db()
    assert netflix.logo != old
    assert default_storage.exists(netflix.logo) and not default_storage.exists(old)


def test_logo_not_found_marks_failed(netflix, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/t/p/w92/n.png", status=404)
    download_provider_logo(provider_id=8)
    netflix.refresh_from_db()
    assert netflix.status == WatchProvider.Status.FAILED


def test_logo_retries_then_marks_failed(netflix, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/t/p/w92/n.png", status=503)
    with pytest.raises(TmdbError):
        download_provider_logo(_ctx(1), provider_id=8)
    netflix.refresh_from_db()
    assert netflix.status == WatchProvider.Status.PENDING
    download_provider_logo(_ctx(DOWNLOAD_RETRY.max_attempts), provider_id=8)
    netflix.refresh_from_db()
    assert netflix.status == WatchProvider.Status.FAILED


def test_invalid_image_marks_failed(netflix, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    tmdb_mock.add("GET", "/t/p/w92/n.png", content=b"<html>nope</html>")
    download_provider_logo(provider_id=8)
    netflix.refresh_from_db()
    assert netflix.status == WatchProvider.Status.FAILED


def test_missing_provider_or_path_is_noop(tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    download_provider_logo(provider_id=999)
    WatchProvider.objects.create(provider_id=9, name="No logo", logo_path="")
    download_provider_logo(provider_id=9)
    assert tmdb_mock.requests == []


def test_stale_job_does_not_overwrite_newer_logo(netflix, tmdb_mock) -> None:  # type: ignore[no-untyped-def]
    """TMDB changed the logo while this job was downloading the old one."""
    import httpx

    def changed_meanwhile(request: httpx.Request) -> httpx.Response:
        WatchProvider.objects.filter(pk=8).update(logo_path="/n2.png", status="pending")
        return httpx.Response(200, content=_png())

    tmdb_mock.add("GET", "/t/p/w92/n.png", callback=changed_meanwhile)
    download_provider_logo(provider_id=8)
    netflix.refresh_from_db()
    assert (netflix.logo_path, netflix.status, netflix.logo) == ("/n2.png", "pending", "")
    written = hashlib.sha256(images.render_provider_logo(_png())).hexdigest()[:8]
    assert not default_storage.exists(f"providers/8-{written}.png")
