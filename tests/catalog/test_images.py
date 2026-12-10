import io

import pytest
from django.core.files.storage import default_storage
from django.template import Context, Template
from PIL import Image, features

from thelist.catalog.images import FORMATS, POSTER_WIDTHS, InvalidImage, render_poster
from thelist.catalog.models import Movie, Poster
from thelist.catalog.tasks import download_poster, ensure_posters

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path) -> None:
    settings.MEDIA_ROOT = tmp_path


def _jpeg(w: int = 1000, h: int = 1500, *, exif: bool = False) -> bytes:
    img = Image.new("RGB", (w, h), (120, 30, 200))
    buf = io.BytesIO()
    kwargs = {}
    if exif:
        data = Image.Exif()
        data[0x010E] = "secret description"
        kwargs["exif"] = data.tobytes()
    img.save(buf, "JPEG", **kwargs)
    return buf.getvalue()


@pytest.fixture
def poster() -> Poster:
    movie = Movie.objects.create(tmdb_id=603, title="The Matrix")
    p = Poster.objects.create(movie=movie, file_path="/p1.jpg", width=1000, height=1500)
    movie.default_poster = p
    movie.save()
    return p


def test_pillow_has_avif() -> None:
    assert features.check("avif")
    assert FORMATS == ("avif", "webp", "jpg")
    assert POSTER_WIDTHS == (185, 342, 500, 780)


def test_render_creates_all_widths_and_formats(poster) -> None:
    files = render_poster(poster, _jpeg())
    assert set(files) == {"avif", "webp", "jpg"}
    for fmt in FORMATS:
        assert sorted(int(w) for w in files[fmt]) == [185, 342, 500, 780]
        for name in files[fmt].values():
            assert name.startswith("posters/603/")
            assert default_storage.exists(name)
    with default_storage.open(files["webp"]["342"]) as f, Image.open(f) as img:
        assert img.size == (342, 513)


def test_no_upscaling(poster) -> None:
    files = render_poster(poster, _jpeg(400, 600))
    assert sorted(int(w) for w in files["jpg"]) == [185, 342]


def test_tiny_original_kept_at_own_width(poster) -> None:
    files = render_poster(poster, _jpeg(120, 180))
    assert list(files["jpg"]) == ["120"]


def test_filenames_content_hashed_and_stable(poster) -> None:
    a = render_poster(poster, _jpeg())
    b = render_poster(poster, _jpeg())
    c = render_poster(poster, _jpeg(1000, 1500, exif=True))
    assert a == b
    assert a["jpg"]["185"] != c["jpg"]["185"]


def test_metadata_stripped(poster) -> None:
    files = render_poster(poster, _jpeg(exif=True))
    for fmt in FORMATS:
        with default_storage.open(files[fmt]["342"]) as f, Image.open(f) as img:
            assert not img.getexif()


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"<html>not an image</html>", id="non-image"),
        pytest.param(_jpeg()[:2000], id="truncated"),
    ],
)
def test_bad_bytes_raise_invalid_image(poster, data) -> None:
    with pytest.raises(InvalidImage):
        render_poster(poster, data)


def _bomb() -> bytes:
    buf = io.BytesIO()
    Image.new("1", (7000, 7000)).save(buf, "PNG")  # 49 Mpx, tiny file
    return buf.getvalue()


def test_decompression_bomb_marks_failed(poster, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=_bomb())
    download_poster(poster_id=poster.pk)
    poster.refresh_from_db()
    assert poster.status == Poster.Status.FAILED
    assert poster.files == {}


def test_download_task_marks_ready(poster, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=_jpeg())
    download_poster(poster_id=poster.pk)
    poster.refresh_from_db()
    assert poster.status == Poster.Status.READY
    assert poster.attempts == 1
    assert "780" in poster.files["avif"]


def test_ready_poster_is_skipped(poster, tmdb_mock) -> None:
    Poster.objects.filter(pk=poster.pk).update(status=Poster.Status.READY)
    download_poster(poster_id=poster.pk)
    assert tmdb_mock.requests == []


@pytest.mark.parametrize("content", [b"garbage", _jpeg()[:2000]], ids=["non-image", "truncated"])
def test_bad_image_marks_failed(poster, tmdb_mock, content) -> None:
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=content)
    download_poster(poster_id=poster.pk)
    poster.refresh_from_db()
    assert poster.status == Poster.Status.FAILED
    assert poster.error


def test_image_404_marks_failed(poster, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", status=404, content=b"")
    download_poster(poster_id=poster.pk)
    poster.refresh_from_db()
    assert poster.status == Poster.Status.FAILED


def test_failed_poster_can_be_retried(poster, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=b"garbage")
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=_jpeg())
    download_poster(poster_id=poster.pk)
    download_poster(poster_id=poster.pk)
    poster.refresh_from_db()
    assert poster.status == Poster.Status.READY
    assert (poster.attempts, poster.error) == (2, "")


def test_ensure_posters_enqueues_pending(
    poster, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    Poster.objects.create(movie=poster.movie, file_path="/p2.jpg")
    Poster.objects.create(movie=poster.movie, file_path="/p3.jpg", status=Poster.Status.READY)
    Poster.objects.create(movie=poster.movie, file_path="/p4.jpg", tmdb_removed=True)
    with django_capture_on_commit_callbacks(execute=True):
        ensure_posters(poster.movie.posters.all())
    jobs = [
        j
        for j in procrastinate_app.connector.jobs.values()
        if j["task_name"] == "catalog.download_poster"
    ]
    assert len(jobs) == 2


def _tag(poster) -> str:  # type: ignore[no-untyped-def]
    tpl = Template('{% load posters %}{% poster_picture poster width=342 alt="The Matrix" %}')
    return tpl.render(Context({"poster": poster}))


def test_poster_picture_renders_sources(poster, tmdb_mock) -> None:
    tmdb_mock.add("GET", "/t/p/original/p1.jpg", content=_jpeg())
    download_poster(poster_id=poster.pk)
    poster.refresh_from_db()
    html = _tag(poster)
    assert '<source type="image/avif"' in html
    assert '<source type="image/webp"' in html
    assert "/media/posters/603/" in html
    assert " 780w" in html
    assert 'alt="The Matrix"' in html
    assert 'width="342" height="513"' in html
    assert "image.tmdb.org" not in html


def test_placeholder_for_pending(poster) -> None:
    html = _tag(poster)
    assert "<picture" not in html
    assert "aspect-[2/3]" in html
    assert "style=" not in html  # CSP: no inline styles


def test_placeholder_for_none() -> None:
    assert "aspect-[2/3]" in _tag(None)
    assert "aspect-[2/3]" in _tag("")


def test_truncated_rendition_is_rewritten(poster) -> None:
    original = _jpeg()
    files = render_poster(poster, original)
    name = files["jpg"]["342"]
    path = default_storage.path(name)
    with open(path, "wb") as f:
        f.write(b"truncated!")  # a worker killed mid-write
    render_poster(poster, original)
    with Image.open(path) as img:
        assert img.width == 342


def test_rendition_written_atomically(poster, monkeypatch) -> None:
    import os

    replaced: list[tuple[str, str]] = []
    real = os.replace

    def spy(src, dst):  # type: ignore[no-untyped-def]
        replaced.append((str(src), str(dst)))
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    files = render_poster(poster, _jpeg())
    names = {default_storage.path(n) for fmt in files.values() for n in fmt.values()}
    assert {dst for _, dst in replaced} == names
    assert all(os.path.dirname(src) == os.path.dirname(dst) for src, dst in replaced)


def test_poster_download_queued_once(
    poster, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    from thelist.catalog.tasks import queue_download

    with django_capture_on_commit_callbacks(execute=True):
        queue_download(poster.pk)
        queue_download(poster.pk)
    jobs = [
        j
        for j in procrastinate_app.connector.jobs.values()
        if j["task_name"] == "catalog.download_poster"
    ]
    assert len(jobs) == 1


def test_max_pixels_16mp(poster) -> None:
    from thelist.catalog.images import MAX_PIXELS

    assert MAX_PIXELS == 16_000_000
    with pytest.raises(InvalidImage):
        render_poster(poster, _jpeg(5000, 4000))
    render_poster(poster, _jpeg(4000, 4000))


def test_failed_write_leaves_no_temp_file(settings, monkeypatch) -> None:
    import os

    from thelist.catalog import images

    def boom(src, dst):  # type: ignore[no-untyped-def]
        raise OSError("disk full")

    monkeypatch.setattr(images.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        images._write_atomic("posters/1/a-92.webp", b"data")
    directory = default_storage.path("posters/1")
    assert [n for n in os.listdir(directory) if n.startswith(".tmp-")] == []


def test_write_is_fsynced(monkeypatch) -> None:
    from thelist.catalog import images

    calls: list[int] = []
    real = images.os.fsync
    monkeypatch.setattr(images.os, "fsync", lambda fd: (calls.append(fd), real(fd)))
    images._write_atomic("posters/2/a-92.webp", b"data")
    assert calls


def test_new_poster_dir_uses_upload_dir_permissions(settings) -> None:
    import os
    import stat

    from thelist.catalog import images

    settings.FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o750
    images._write_atomic("posters/3/a-92.webp", b"data")
    for d in ("posters", "posters/3"):
        assert stat.S_IMODE(os.stat(default_storage.path(d)).st_mode) == 0o750


def test_written_image_uses_upload_file_permissions(settings) -> None:
    import os
    import stat

    from thelist.catalog import images

    settings.FILE_UPLOAD_PERMISSIONS = 0o640
    images._write_atomic("posters/4/a-92.webp", b"data")
    assert stat.S_IMODE(os.stat(default_storage.path("posters/4/a-92.webp")).st_mode) == 0o640

    settings.FILE_UPLOAD_PERMISSIONS = 0o644
    images._write_atomic("posters/4/b-92.webp", b"data")
    assert stat.S_IMODE(os.stat(default_storage.path("posters/4/b-92.webp")).st_mode) == 0o644


def _ctx(attempts: int):  # type: ignore[no-untyped-def]
    from types import SimpleNamespace

    return SimpleNamespace(job=SimpleNamespace(attempts=attempts))


def test_tmdb_error_before_last_attempt_retries(poster, tmdb_mock) -> None:
    from thelist.catalog.tmdb import TmdbError

    tmdb_mock.add("GET", "/t/p/original/p1.jpg", status=503, content=b"")
    with pytest.raises(TmdbError):
        download_poster(_ctx(0), poster_id=poster.pk)
    poster.refresh_from_db()
    assert poster.status == Poster.Status.PENDING


def test_tmdb_error_on_last_attempt_marks_failed(poster, tmdb_mock) -> None:
    from thelist.catalog.tasks import DOWNLOAD_RETRY

    tmdb_mock.add("GET", "/t/p/original/p1.jpg", status=503, content=b"")
    download_poster(_ctx(DOWNLOAD_RETRY.max_attempts), poster_id=poster.pk)
    poster.refresh_from_db()
    assert poster.status == Poster.Status.FAILED
    assert "503" in poster.error
