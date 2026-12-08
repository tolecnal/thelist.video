import io
from pathlib import Path

import pytest
from django.test import Client
from PIL import Image

from thelist.lists import og, tasks
from thelist.lists.models import ListItem, MovieList

pytestmark = pytest.mark.django_db
V = MovieList.Visibility


@pytest.fixture(autouse=True)
def _media(settings, tmp_path) -> Path:
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


def _poster_file(root: Path, movie) -> None:  # type: ignore[no-untyped-def]
    path = root / movie.default_poster.files["jpg"]["342"]
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (342, 513), (40, 120, 200)).save(buf, "JPEG")
    path.write_bytes(buf.getvalue())


def _check_jpeg(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    assert img.format == "JPEG" and img.size == (1200, 630)
    return img


def test_render_size_and_format(owner, make_list, make_movie, _media) -> None:
    movies = [make_movie(i, poster_ready=True) for i in (1, 2, 3, 4, 5)]
    for m in movies:
        _poster_file(_media, m)
    img = _check_jpeg(og.render_og(make_list(owner, "Heists", movies=movies)))
    # A poster pixel shows on the right; the left stays the dark background.
    assert img.getpixel((1000, 315))[2] > 150
    assert sum(img.getpixel((20, 20))) < 60


@pytest.mark.parametrize(
    "title", ["x" * 120, "Word " * 40, "千と千尋の神隠し とても長いタイトル" * 3, "😀🎬 ✨", "a"]
)
def test_render_handles_long_and_non_latin_titles(owner, make_list, title) -> None:
    _check_jpeg(og.render_og(make_list(owner, title[:120])))


def test_wrap_caps_at_three_lines_with_ellipsis() -> None:
    font = og.title_font()
    lines = og.wrap("word " * 80, font, 480)
    assert len(lines) == 3 and lines[-1].endswith("…")
    assert all(font.getlength(line) <= 480 for line in lines)
    long = og.wrap("x" * 120, font, 480)
    assert all(font.getlength(line) <= 480 for line in long)


def test_render_empty_list(owner, make_list) -> None:
    _check_jpeg(og.render_og(make_list(owner, "Nothing yet")))


def test_unlisted_og_hash_rotates_with_share_token_and_grid_count(
    owner, make_list, make_movie
) -> None:
    movies = [make_movie(i, poster_ready=True) for i in range(1, 6)]
    lst = make_list(owner, "Secret", visibility=V.UNLISTED, movies=movies)
    before_token = og.og_hash(lst)
    lst.regenerate_token()
    assert og.og_hash(lst) != before_token
    before_count = og.og_hash(lst, grid="2x2")
    ListItem.objects.create(list=lst, movie=make_movie(99, poster_ready=True), position=10)
    assert og.og_hash(lst, grid="2x2") != before_count


def test_render_with_pending_posters(owner, make_list, make_movie) -> None:
    # Posters not downloaded yet, and a ready poster whose file is missing on disk.
    lst = make_list(owner, movies=[make_movie(1), make_movie(2, poster_ready=True)])
    _check_jpeg(og.render_og(lst))


def test_hash_changes_with_title_and_first_four_only(owner, make_list, make_movie) -> None:
    movies = [make_movie(i, poster_ready=True) for i in range(1, 7)]
    lst = make_list(owner, "T", movies=movies)
    h = og.og_hash(lst)
    # Swapping the 5th and 6th items doesn't touch the preview.
    a, b = lst.items.filter(position__in=(4, 5))
    a.position, b.position = b.position, a.position
    ListItem.objects.bulk_update([a, b], ["position"])
    assert og.og_hash(lst) == h
    first = lst.items.get(position=0)
    first.position, a.position = a.position, 0
    ListItem.objects.bulk_update([first, a], ["position"])
    assert og.og_hash(lst) != h
    h2 = og.og_hash(lst)
    lst.title = "New"
    assert og.og_hash(lst) != h2


def test_hash_follows_chosen_poster(owner, make_list, make_movie) -> None:
    m = make_movie(1, poster_ready=True)
    lst = make_list(owner, movies=[m])
    h = og.og_hash(lst)
    item = lst.items.get()
    item.poster = m.posters.create(
        file_path="/alt.jpg", status="ready", files={"jpg": {"342": "posters/1/alt-342.jpg"}}
    )
    item.save()
    assert og.og_hash(lst) != h


def test_task_writes_file_and_skips_unchanged(owner, make_list, _media, monkeypatch) -> None:
    lst = make_list(owner, "Public")
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    assert lst.og_image.startswith(f"og/{lst.short_id}-") and lst.og_image.endswith(".jpg")
    assert lst.og_hash == og.og_hash(lst)
    _check_jpeg((_media / lst.og_image).read_bytes())
    monkeypatch.setattr(og, "render_og", lambda lst: pytest.fail("re-rendered"))
    tasks.render_og(list_id=lst.pk)


def test_task_replaces_old_file(owner, make_list, _media) -> None:
    lst = make_list(owner, "Before")
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    old = lst.og_image
    lst.title = "After"
    lst.save()
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    assert lst.og_image != old
    assert (_media / lst.og_image).exists() and not (_media / old).exists()


def test_task_skips_private_and_missing(owner, make_list) -> None:
    lst = make_list(owner, visibility=V.PRIVATE)
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    assert lst.og_image == ""
    tasks.render_og(list_id=999_999)


def test_queue_og_defers_once(
    owner, make_list, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    lst = make_list(owner)
    with django_capture_on_commit_callbacks(execute=True):
        tasks.queue_og(lst)
        tasks.queue_og(lst)
    jobs = [
        j for j in procrastinate_app.connector.jobs.values() if j["task_name"] == "lists.render_og"
    ]
    assert len(jobs) == 1 and jobs[0]["args"] == {"list_id": lst.pk}


def test_private_switch_deletes_og(owner, make_list, _media) -> None:
    lst = make_list(owner, "Going dark")
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    path = _media / lst.og_image
    assert path.exists()
    c = Client()
    c.force_login(owner)
    r = c.post(lst.get_absolute_url() + "edit/", {"title": "Going dark", "visibility": "private"})
    assert r.status_code == 302
    lst.refresh_from_db()
    assert not path.exists() and lst.og_image == "" and lst.og_hash == ""


def test_delete_list_deletes_og(owner, make_list, _media) -> None:
    lst = make_list(owner)
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    path = _media / lst.og_image
    c = Client()
    c.force_login(owner)
    c.post(lst.get_absolute_url() + "delete/", {"confirm": "yes"})
    assert not path.exists()


def test_detail_og_tags_public_and_unlisted(owner, make_list, _media) -> None:
    pub = make_list(owner, "Pub & Co", description="Great films")
    html = Client().get(pub.get_absolute_url()).content.decode()
    assert '<meta property="og:title" content="Pub &amp; Co">' in html
    assert '<meta property="og:description" content="Great films">' in html
    assert f'<meta property="og:url" content="http://testserver{pub.get_absolute_url()}">' in html
    assert 'content="http://testserver/static/img/og-default.jpg"' in html
    assert '<meta name="twitter:card" content="summary_large_image">' in html
    tasks.render_og(list_id=pub.pk)
    pub.refresh_from_db()
    html = Client().get(pub.get_absolute_url()).content.decode()
    assert f'<meta property="og:image" content="http://testserver/media/{pub.og_image}">' in html

    unl = make_list(owner, "Secret-ish", visibility=V.UNLISTED)
    html = Client().get(unl.share_url()).content.decode()
    assert f'<meta property="og:url" content="http://testserver{unl.share_url()}">' in html
    assert 'property="og:image"' in html


def test_no_og_tags_for_private(owner, make_list) -> None:
    lst = make_list(owner, visibility=V.PRIVATE)
    c = Client()
    c.force_login(owner)
    html = c.get(lst.get_absolute_url()).content.decode()
    assert "og:" not in html and "twitter:" not in html


def test_movie_page_og_tags(make_movie) -> None:
    m = make_movie(603, "The Matrix", poster_ready=True, overview="A hacker.")
    html = Client().get(m.get_absolute_url()).content.decode()
    assert '<meta property="og:type" content="video.movie">' in html
    assert '<meta property="og:title" content="The Matrix">' in html
    assert 'content="http://testserver/media/posters/603/hash-500.jpg"' in html
    bare = make_movie(604, "No Poster")
    html = Client().get(bare.get_absolute_url()).content.decode()
    assert '<meta property="og:title" content="No Poster">' in html
    assert "og:image" not in html


def test_default_og_image_committed() -> None:
    path = Path(__file__).parents[2] / "src/thelist/static/img/og-default.jpg"
    _check_jpeg(path.read_bytes())


def _og_jobs(app) -> list[int]:  # type: ignore[no-untyped-def]
    return sorted(
        j["args"]["list_id"]
        for j in app.connector.jobs.values()
        if j["task_name"] == "lists.render_og"
    )


def test_poster_ready_requeues_previews_showing_it(
    owner, make_list, make_movie, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    movie = make_movie(1)
    chosen = movie.posters.create(file_path="/chosen.jpg")
    pub = make_list(owner, "Uses default", movies=[movie])
    picked = make_list(owner, "Uses chosen", movies=[movie])
    picked.items.update(poster=chosen)
    make_list(owner, "Private", visibility=V.PRIVATE, movies=[movie])
    with django_capture_on_commit_callbacks(execute=True):
        movie.default_poster.status = "ready"
        movie.default_poster.save()
    assert _og_jobs(procrastinate_app) == [pub.pk]
    with django_capture_on_commit_callbacks(execute=True):
        chosen.status = "ready"
        chosen.save()
    assert _og_jobs(procrastinate_app) == sorted([pub.pk, picked.pk])


def test_pending_poster_save_queues_nothing(
    owner, make_list, make_movie, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    movie = make_movie(1)
    make_list(owner, movies=[movie])
    with django_capture_on_commit_callbacks(execute=True):
        movie.default_poster.attempts = 1
        movie.default_poster.save()
    assert _og_jobs(procrastinate_app) == []


def test_ready_poster_resave_without_status_queues_nothing(
    owner, make_list, make_movie, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    movie = make_movie(1, poster_ready=True)
    make_list(owner, movies=[movie])
    with django_capture_on_commit_callbacks(execute=True):
        movie.default_poster.vote_average = 7
        movie.default_poster.save(update_fields=["vote_average"])
    assert _og_jobs(procrastinate_app) == []


@pytest.mark.parametrize("text", ["å", "Ø", "é", "Ж"])
def test_title_font_has_real_glyphs_for_accents_and_cyrillic(text) -> None:
    font = og.title_font()
    missing = font.getmask("￿").getbbox()
    assert font.getmask(text).getbbox() != missing
    assert bytes(font.getmask(text)) != bytes(font.getmask("￿"))


def test_stale_edit_does_not_orphan_preview_files(owner, make_list, _media) -> None:
    lst = make_list(owner, "Race")
    tasks.render_og(list_id=lst.pk)
    stale = MovieList.objects.get(pk=lst.pk)  # the edit request loaded this
    lst.refresh_from_db()
    lst.title = "Race 2"
    lst.save()
    tasks.render_og(list_id=lst.pk)  # worker renders a new file, deletes the old one
    c = Client()
    c.force_login(owner)
    # The edit view works from its own copy; simulate it with the stale instance's values.
    from thelist.lists.forms import ListForm

    form = ListForm({"title": "Race 2", "visibility": "private"}, instance=stale)
    assert form.is_valid()
    from thelist.lists import views

    views.save_list(form)
    assert list((_media / "og").iterdir()) == []
    lst.refresh_from_db()
    assert lst.og_image == "" and lst.visibility == V.PRIVATE


def test_delete_og_removes_every_file_for_the_list(owner, make_list, _media) -> None:
    lst = make_list(owner)
    (_media / "og").mkdir()
    for name in (f"{lst.short_id}-aaaaaaaaaaaa.jpg", f"{lst.short_id}-bbbbbbbbbbbb.jpg"):
        (_media / "og" / name).write_bytes(b"x")
    (_media / "og" / "zzzzzzzz-cccccccccccc.jpg").write_bytes(b"x")
    tasks.delete_og(lst)
    assert [p.name for p in (_media / "og").iterdir()] == ["zzzzzzzz-cccccccccccc.jpg"]
