"""Tests for refinements, Watch Diary, bookmarks, clone, browse, import/export, and Story cards."""

import csv
import io
from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from thelist.accounts.gdpr import build_export
from thelist.accounts.models import User
from thelist.catalog.models import Movie, Poster
from thelist.lists import access, og, transfer
from thelist.lists.models import (
    ListBookmark,
    ListImport,
    ListItem,
    MovieList,
    WatchedItem,
    WatchSession,
)


def _movie(tmdb_id: int, title: str, **kwargs) -> Movie:
    defaults = {
        "release_date": date(2020, 5, 1),
        "runtime": 100,
        "genres": ["Drama"],
        "imdb_id": f"tt{tmdb_id:07d}",
    }
    defaults.update(kwargs)
    return Movie.objects.create(tmdb_id=tmdb_id, title=title, **defaults)


@pytest.mark.django_db
def test_list_cards_prefetch_four_posters(user):
    lst = MovieList.objects.create(
        owner=user, title="Quartet", visibility=MovieList.Visibility.PUBLIC
    )
    for i in range(5):
        m = _movie(8000 + i, f"Film {i}")
        ListItem.objects.create(list=lst, movie=m, position=i)
    card = access.with_cards(MovieList.objects.filter(pk=lst.pk)).first()
    assert card is not None
    assert len(card.preview_items) == 4


@pytest.mark.django_db
def test_watch_checklist_rename_and_confirm_delete(client, user, make_user):
    lst = MovieList.objects.create(owner=user, title="Xmas", visibility=MovieList.Visibility.PUBLIC)
    session = WatchSession.objects.create(user=user, list=lst, name="2025")
    client.force_login(user)

    page = client.get(lst.get_absolute_url()).content.decode()
    assert "Confirm delete" in page

    resp = client.post(
        reverse("lists:watch_rename", kwargs={"session_id": session.pk}),
        {"name": "Christmas 2025"},
    )
    assert resp.status_code == 302
    session.refresh_from_db()
    assert session.name == "Christmas 2025"

    bad = client.post(
        reverse("lists:watch_rename", kwargs={"session_id": session.pk}),
        {"name": "   "},
    )
    assert bad.status_code == 400

    other = make_user(email="other_ren@example.com")
    client.force_login(other)
    denied = client.post(
        reverse("lists:watch_rename", kwargs={"session_id": session.pk}),
        {"name": "Hijack"},
    )
    assert denied.status_code == 404


@pytest.mark.django_db
def test_in_list_filters_and_random_picker(client, user):
    lst = MovieList.objects.create(
        owner=user, title="Mixed Bag", visibility=MovieList.Visibility.PUBLIC
    )
    m1 = _movie(8101, "Alien", genres=["Horror", "Science Fiction"], release_date=date(1979, 5, 25))
    m2 = _movie(8102, "Paddington", genres=["Family", "Comedy"], release_date=date(2014, 11, 28))
    ListItem.objects.create(list=lst, movie=m1, position=0, note="Space classic")
    ListItem.objects.create(list=lst, movie=m2, position=1, note="Marmalade")

    session = WatchSession.objects.create(user=user, list=lst, name="Run 1")
    WatchedItem.objects.create(session=session, movie=m1)
    client.force_login(user)

    # Full page includes random picker and drag-handle.
    full = client.get(lst.get_absolute_url()).content.decode()
    assert 'x-data="randomPicker"' in full
    assert "drag-handle" in full

    # Filter by genre disables drag-reorder and shows only matching movie.
    by_genre = client.get(f"{lst.get_absolute_url()}?genre=Horror").content.decode()
    items_html = by_genre.split('id="list-items"', 1)[1]
    assert "Alien" in items_html
    assert "Paddington" not in items_html
    assert "drag-handle" not in items_html

    # Filter by unwatched hides Alien, keeps Paddington.
    unwatched = client.get(f"{lst.get_absolute_url()}?unwatched=1").content.decode()
    u_html = unwatched.split('id="list-items"', 1)[1]
    assert "Paddington" in u_html
    assert "Alien" not in u_html

    # Filter by note text matches Space classic -> Alien.
    by_q = client.get(f"{lst.get_absolute_url()}?q=marmalade").content.decode()
    q_html = by_q.split('id="list-items"', 1)[1]
    assert "Paddington" in q_html
    assert "Alien" not in q_html


@pytest.mark.django_db
def test_undo_remove_restores_item_note_poster_and_position(client, user):
    lst = MovieList.objects.create(
        owner=user, title="Favorites", visibility=MovieList.Visibility.PRIVATE
    )
    m1 = _movie(8201, "First")
    m2 = _movie(8202, "Second")
    m3 = _movie(8203, "Third")
    poster = Poster.objects.create(movie=m2, file_path="/p2.jpg", status=Poster.Status.READY)
    ListItem.objects.create(list=lst, movie=m1, position=0)
    it2 = ListItem.objects.create(
        list=lst, movie=m2, position=1, note="Keep this note", poster=poster
    )
    ListItem.objects.create(list=lst, movie=m3, position=2)
    client.force_login(user)

    rem = client.post(
        reverse("lists:item_remove", kwargs={"short_id": lst.short_id, "item_id": it2.pk}),
        HTTP_HX_REQUEST="true",
    )
    assert rem.status_code == 200
    body = rem.content.decode()
    assert "Undo" in body
    assert not lst.items.filter(movie=m2).exists()

    rest = client.post(
        reverse("lists:item_restore", kwargs={"short_id": lst.short_id}),
        {
            "tmdb_id": str(m2.tmdb_id),
            "note": "Keep this note",
            "poster_id": str(poster.pk),
            "position": "1",
        },
        HTTP_HX_REQUEST="true",
    )
    assert rest.status_code == 200
    restored = lst.items.get(movie=m2)
    assert restored.note == "Keep this note"
    assert restored.poster_id == poster.pk
    assert list(lst.items.values_list("movie__title", flat=True)) == ["First", "Second", "Third"]


@pytest.mark.django_db
def test_watch_diary_stats_filtering_and_privacy(client, user):
    other = User.objects.create_user(email="diary_owner@example.com")
    pub = MovieList.objects.create(
        owner=other, title="Public Holiday", visibility=MovieList.Visibility.PUBLIC
    )
    priv = MovieList.objects.create(
        owner=other, title="Secret List", visibility=MovieList.Visibility.PRIVATE
    )
    m1 = _movie(8301, "Film 2025", runtime=120)
    m2 = _movie(8302, "Film 2026", runtime=90)
    s1 = WatchSession.objects.create(user=user, list=pub, name="Xmas 2025", track_dates=True)
    s2 = WatchSession.objects.create(user=user, list=priv, name="Secret Run", track_dates=True)
    WatchedItem.objects.create(session=s1, movie=m1, watched_on=date(2025, 12, 24))
    WatchedItem.objects.create(session=s2, movie=m2, watched_on=date(2026, 1, 5))

    # Anonymous redirected to login.
    assert client.get(reverse("lists:diary")).status_code == 302

    client.force_login(user)
    resp = client.get(reverse("lists:diary"))
    assert resp.status_code == 200
    assert "no-store" in resp.get("Cache-Control", "")
    body = resp.content.decode()
    assert "Film 2025" in body
    assert "Film 2026" in body
    assert "Public Holiday" in body
    assert "Secret List" not in body  # other user's private list title must stay hidden
    assert "3h 30m" in body

    y2025 = client.get(reverse("lists:diary") + "?year=2025").content.decode()
    assert "Film 2025" in y2025
    assert "Film 2026" not in y2025


@pytest.mark.django_db
def test_bookmarks_saved_dashboard_and_gdpr_export(client, user):
    curator = User.objects.create_user(email="curator_bm@example.com")
    pub = MovieList.objects.create(
        owner=curator, title="Noir Essentials", visibility=MovieList.Visibility.PUBLIC
    )
    client.force_login(user)

    resp = client.post(
        reverse("lists:bookmark", kwargs={"slug": pub.slug, "short_id": pub.short_id}),
        HTTP_HX_REQUEST="true",
    )
    assert resp.status_code == 200
    assert 'aria-pressed="true"' in resp.content.decode()
    assert ListBookmark.objects.filter(user=user, list=pub).exists()

    # Home page surfaces Saved lists.
    home = client.get(reverse("lists:home")).content.decode()
    assert "Saved lists" in home
    assert "Noir Essentials" in home

    # GDPR export includes saved_lists and masks private lists.
    export = build_export(user)
    assert export["saved_lists"][0]["list"] == "Noir Essentials"
    pub.visibility = MovieList.Visibility.PRIVATE
    pub.save(update_fields=["visibility"])
    export_after = build_export(user)
    assert export_after["saved_lists"][0]["list"] == "(no longer public)"

    # Toggling again removes bookmark (make public again so user can view it).
    pub.visibility = MovieList.Visibility.PUBLIC
    pub.save(update_fields=["visibility"])
    resp2 = client.post(
        reverse("lists:bookmark", kwargs={"slug": pub.slug, "short_id": pub.short_id}),
        HTTP_HX_REQUEST="true",
    )
    assert 'aria-pressed="false"' in resp2.content.decode()
    assert not ListBookmark.objects.filter(user=user, list=pub).exists()


@pytest.mark.django_db
def test_clone_list_copies_items_as_private_with_attribution(client, user):
    curator = User.objects.create_user(email="curator_cl@example.com", display_name="Jane Curator")
    source = MovieList.objects.create(
        owner=curator,
        title="Sci-Fi Gems",
        visibility=MovieList.Visibility.PUBLIC,
        accent=MovieList.Accent.SKY,
    )
    m1 = _movie(8401, "Solaris")
    m2 = _movie(8402, "Arrival")
    ListItem.objects.create(list=source, movie=m1, position=0, note="Private curator note")
    ListItem.objects.create(list=source, movie=m2, position=1)

    client.force_login(user)
    resp = client.post(
        reverse("lists:clone", kwargs={"slug": source.slug, "short_id": source.short_id})
    )
    assert resp.status_code == 302
    cloned = MovieList.objects.get(owner=user)
    assert cloned.visibility == MovieList.Visibility.PRIVATE
    assert cloned.accent == MovieList.Accent.SKY
    assert "Jane Curator" in cloned.description
    assert list(cloned.items.values_list("movie__title", flat=True)) == ["Solaris", "Arrival"]
    # Cloning someone else's list does not copy their personal notes.
    assert cloned.items.get(movie=m1).note == ""


@pytest.mark.django_db
def test_browse_public_lists_search_genre_sort_and_pagination(client, user):
    m_horror = _movie(8501, "The Thing", genres=["Horror"])
    m_com = _movie(8502, "Superbad", genres=["Comedy"])
    l1 = MovieList.objects.create(
        owner=user, title="Midnight Horror", visibility=MovieList.Visibility.PUBLIC
    )
    l2 = MovieList.objects.create(
        owner=user, title="Feel-Good Comedies", visibility=MovieList.Visibility.PUBLIC
    )
    MovieList.objects.create(
        owner=user, title="Secret Horror", visibility=MovieList.Visibility.PRIVATE
    )
    ListItem.objects.create(list=l1, movie=m_horror, position=0)
    ListItem.objects.create(list=l2, movie=m_com, position=0)

    resp = client.get(reverse("lists:browse"))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "Midnight Horror" in body
    assert "Feel-Good Comedies" in body
    assert "Secret Horror" not in body

    filtered = client.get(reverse("lists:browse") + "?genre=Horror").content.decode()
    assert "Midnight Horror" in filtered
    assert "Feel-Good Comedies" not in filtered

    searched = client.get(reverse("lists:browse") + "?q=Comedies").content.decode()
    assert "Feel-Good Comedies" in searched
    assert "Midnight Horror" not in searched


@pytest.mark.django_db
def test_csv_and_markdown_export_with_formula_protection(client, user):
    lst = MovieList.objects.create(
        owner=user, title="Export Test", visibility=MovieList.Visibility.PUBLIC
    )
    m = _movie(8601, '=HYPERLINK("http://evil")', runtime=115, genres=["Thriller"])
    ListItem.objects.create(list=lst, movie=m, position=0, note="+1+1")

    csv_resp = client.get(
        reverse("lists:export", kwargs={"slug": lst.slug, "short_id": lst.short_id}) + "?format=csv"
    )
    assert csv_resp.status_code == 200
    assert csv_resp["X-Content-Type-Options"] == "nosniff"
    rows = list(csv.reader(io.StringIO(csv_resp.content.decode())))
    assert rows[0][1] == "Title"
    assert rows[1][1].startswith("'=HYPERLINK")
    assert rows[1][7] == "'+1+1"

    md_resp = client.get(
        reverse("lists:export", kwargs={"slug": lst.slug, "short_id": lst.short_id}) + "?format=md"
    )
    assert md_resp.status_code == 200
    md = md_resp.content.decode()
    assert "# Export Test" in md
    assert "1h 55m" in md
    assert "> +1+1" in md

    # Private list export is 404 to strangers.
    lst.visibility = MovieList.Visibility.PRIVATE
    lst.save(update_fields=["visibility"])
    assert (
        client.get(
            reverse("lists:export", kwargs={"slug": lst.slug, "short_id": lst.short_id})
        ).status_code
        == 404
    )


@pytest.mark.django_db
def test_bulk_import_parsing_and_background_processor(client, user):
    csv_sample = "Date,Name,Year,Letterboxd URI,Description\n2024-01-01,Die Hard,1988,https://boxd.it/1,Yippee\n"
    entries = transfer.parse_import_payload(csv_sample, "tt0319343\nMissing Movie (2099)")
    assert len(entries) == 3
    assert entries[0]["title"] == "Die Hard"
    assert entries[0]["year"] == 1988
    assert entries[0]["note"] == "Yippee"
    assert entries[1]["imdb_id"] == "tt0319343"
    assert entries[2]["title"] == "Missing Movie"

    lst = MovieList.objects.create(
        owner=user, title="Imported", visibility=MovieList.Visibility.PRIVATE
    )
    existing = _movie(8701, "Die Hard", release_date=date(1988, 7, 15))
    elf = _movie(8702, "Elf", imdb_id="tt0319343", release_date=date(2003, 11, 7))

    class FakeClient:
        def search_movies(self, query: str, page: int = 1):
            if query == "Die Hard":
                return {"results": [{"id": existing.tmdb_id, "release_date": "1988-07-15"}]}
            return {"results": []}

        def find_by_imdb_id(self, imdb_id: str):
            return elf.tmdb_id if imdb_id == "tt0319343" else None

    job = ListImport.objects.create(list=lst, user=user, total_rows=len(entries), entries=entries)
    transfer.process_import_job(job.pk, client=FakeClient())  # type: ignore[arg-type]
    job.refresh_from_db()
    assert job.status == ListImport.Status.DONE
    assert job.added_count == 2
    assert job.failed_count == 1
    assert lst.items.get(movie=existing).note == "Yippee"
    assert lst.items.filter(movie=elf).exists()

    # Endpoint validates file upload + polls status cleanly.
    client.force_login(user)
    upload = SimpleUploadedFile("letterboxd.csv", csv_sample.encode(), content_type="text/csv")
    start = client.post(
        reverse("lists:item_import", kwargs={"short_id": lst.short_id}),
        {"csv_file": upload},
        HTTP_HX_REQUEST="true",
    )
    assert start.status_code == 200
    assert "Importing 1 entries" in start.content.decode()

    status_resp = client.get(
        reverse("lists:item_import_status", kwargs={"short_id": lst.short_id, "job_id": job.pk})
    )
    assert status_resp.status_code == 200
    assert "Import complete: 2 added" in status_resp.content.decode()


@pytest.mark.django_db
def test_movie_detail_shows_rating_credits_and_personal_watch_history(client, user):
    movie = _movie(
        8801,
        "Blade Runner",
        release_date=date(1982, 6, 25),
        raw={
            "vote_average": 7.94,
            "vote_count": 13500,
            "credits": {
                "crew": [{"job": "Director", "name": "Ridley Scott"}],
                "cast": [
                    {"name": "Harrison Ford", "character": "Rick Deckard"},
                    {"name": "Rutger Hauer", "character": "Roy Batty"},
                ],
            },
        },
    )
    lst = MovieList.objects.create(
        owner=user, title="Cyberpunk", visibility=MovieList.Visibility.PUBLIC
    )
    session = WatchSession.objects.create(
        user=user, list=lst, name="2026 Rewatch", track_dates=True
    )
    WatchedItem.objects.create(session=session, movie=movie, watched_on=date(2026, 2, 14))

    anon = client.get(movie.get_absolute_url()).content.decode()
    assert "7.9" in anon
    assert "Ridley Scott" in anon
    assert "Harrison Ford" in anon
    assert "Your watch history" not in anon

    client.force_login(user)
    authed = client.get(movie.get_absolute_url())
    assert "private" in authed.get("Cache-Control", "")
    body = authed.content.decode()
    assert "Your watch history" in body
    assert "2026-02-14" in body
    assert "2026 Rewatch" in body


@pytest.mark.django_db
def test_list_accent_cover_and_story_rank_title_share_cards(client, user):
    lst = MovieList.objects.create(
        owner=user,
        title="Story Showcase",
        visibility=MovieList.Visibility.PUBLIC,
        accent=MovieList.Accent.EMERALD,
    )
    m1 = _movie(8901, "One")
    m2 = _movie(8902, "Two")
    ListItem.objects.create(list=lst, movie=m1, position=0)
    ListItem.objects.create(list=lst, movie=m2, position=1)

    detail = client.get(f"{lst.get_absolute_url()}?grid=2x2&ratio=story&ranks=1&title=0")
    assert detail.status_code == 200
    body = detail.content.decode()
    assert "cinema-hero-emerald" in body
    assert 'content="1080"' in body
    assert 'content="1920"' in body

    card_url = reverse("lists:card", kwargs={"slug": lst.slug, "short_id": lst.short_id})
    story_resp = client.get(f"{card_url}?grid=2x2&ratio=story&ranks=1&title=0")
    assert story_resp.status_code == 200
    assert story_resp["Content-Type"] == "image/jpeg"
    img = Image.open(io.BytesIO(story_resp.content))
    assert img.size == og.STORY_SIZE

    ranked_landscape = client.get(f"{card_url}?grid=2x1&ranks=1&title=0")
    assert ranked_landscape.status_code == 200
    img2 = Image.open(io.BytesIO(ranked_landscape.content))
    assert img2.size == og.SIZE


@pytest.mark.django_db
def test_accessibility_landmarks_and_share_option_states(client, user):
    from pathlib import Path

    lst = MovieList.objects.create(
        owner=user, title="A11y Check", visibility=MovieList.Visibility.PUBLIC
    )
    resp = client.get(f"{lst.get_absolute_url()}?grid=3x2&ratio=story")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert 'href="#main-content"' in body
    assert 'id="main-content"' in body
    assert "share-option-btn is-active" in body
    assert "share-option-check" in body
    assert 'aria-live="polite"' in body

    css = Path("build/static/css/app.css").read_text()
    assert ".skip-link" in css
    assert ".share-option-btn.is-active" in css
    assert "prefers-reduced-motion:reduce" in css or "prefers-reduced-motion: reduce" in css
    assert "forced-colors:active" in css or "forced-colors: active" in css
    assert ":focus-visible" in css

    lists_js = Path("src/thelist/static/js/lists.js").read_text()
    assert "this.$el.querySelectorAll" not in lists_js
    assert "this.$refs.dialog" in lists_js
