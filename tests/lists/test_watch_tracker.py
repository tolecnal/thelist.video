"""Tests for loading poster placeholders and repeated/annual watch checklists."""

from datetime import date

import pytest
from django.template import Context, Template
from django.test import Client
from django.utils import timezone

from thelist.accounts import gdpr
from thelist.catalog.models import Poster
from thelist.lists.models import MovieList, WatchedItem, WatchSession

pytestmark = pytest.mark.django_db
V = MovieList.Visibility
HX = {"HX-Request": "true"}


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def viewer(make_user):  # type: ignore[no-untyped-def]
    return make_user("viewer@example.com")


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(user)
    return c


# ---- 1. Visual loading placeholders while backend fetches posters/search


def test_pending_poster_shows_animated_loading_placeholder(make_movie) -> None:
    p = make_movie(1).default_poster
    t = Template("{% load posters %}{% poster_picture p width=64 alt='Alien' %}")
    html = t.render(Context({"p": p}))
    assert 'data-loading-poster="1"' in html
    assert "poster-loading" in html
    assert "poster-spinner" in html
    assert "style=" not in html

    # Once failed, placeholder is static (no loading spinner).
    p.status = Poster.Status.FAILED
    p.save()
    failed_html = t.render(Context({"p": p}))
    assert "poster-loading" not in failed_html
    assert "poster-spinner" not in failed_html
    assert "<svg" in failed_html


def test_search_pages_include_htmx_loading_indicator(owner, make_list) -> None:
    c = _as(owner)
    assert 'id="search-spinner"' in c.get("/movies/search/").content.decode()
    lst = make_list(owner)
    assert 'id="add-search-spinner"' in c.get(lst.get_absolute_url() + "edit/").content.decode()


# ---- 2. Repeated / annual watch checklists (checkbox + optional dates + custom date)


def test_multiple_annual_watch_sessions_track_independently(owner, make_list, make_movie) -> None:
    m1 = make_movie(10, "Die Hard")
    m2 = make_movie(11, "Home Alone")
    lst = make_list(owner, "Christmas Movies", movies=[m1, m2])
    c = _as(owner)

    # Create 2025 checklist (simple checkboxes, no dates) and 2026 checklist (with dates).
    r1 = c.post(f"/lists/{lst.short_id}/watch/", {"name": "Christmas 2025"})
    assert r1.status_code == 302
    s2025 = WatchSession.objects.get(user=owner, name="Christmas 2025")
    assert s2025.track_dates is False

    r2 = c.post(f"/lists/{lst.short_id}/watch/", {"name": "Christmas 2026", "track_dates": "1"})
    assert r2.status_code == 302
    s2026 = WatchSession.objects.get(user=owner, name="Christmas 2026")
    assert s2026.track_dates is True

    # Check off m1 in 2025 (no date recorded, no date picker shown).
    tog25 = c.post(f"/lists/watch/{s2025.pk}/toggle/", {"movie_id": m1.pk}, headers=HX)
    assert tog25.status_code == 200
    html25 = tog25.content.decode()
    assert 'aria-checked="true"' in html25
    assert 'type="date"' not in html25
    assert "1 / 2 watched (50%)" in html25
    assert WatchedItem.objects.get(session=s2025, movie=m1).watched_on is None

    # 2026 is still at 0/2; checking off m2 in 2026 defaults watched_on to today's date.
    tog26 = c.post(f"/lists/watch/{s2026.pk}/toggle/", {"movie_id": m2.pk}, headers=HX)
    assert tog26.status_code == 200
    html26 = tog26.content.decode()
    today_iso = timezone.localdate().isoformat()
    assert f'value="{today_iso}"' in html26
    assert "1 / 2 watched (50%)" in html26
    assert WatchedItem.objects.get(session=s2026, movie=m2).watched_on == timezone.localdate()

    # Set a custom date on m2 in 2026.
    custom = c.post(
        f"/lists/watch/{s2026.pk}/date/",
        {"movie_id": m2.pk, "watched_on": "2025-12-24"},
        headers=HX,
    )
    assert custom.status_code == 200
    assert 'value="2025-12-24"' in custom.content.decode()
    assert WatchedItem.objects.get(session=s2026, movie=m2).watched_on == date(2025, 12, 24)

    # Invalid custom date returns 400.
    bad = c.post(
        f"/lists/watch/{s2026.pk}/date/",
        {"movie_id": m2.pk, "watched_on": "not-a-date"},
        headers=HX,
    )
    assert bad.status_code == 400

    # Unchecking removes the WatchedItem and drops progress back to 0/2.
    uncheck = c.post(f"/lists/watch/{s2026.pk}/toggle/", {"movie_id": m2.pk}, headers=HX)
    assert uncheck.status_code == 200
    assert "0 / 2 watched (0%)" in uncheck.content.decode()
    assert not WatchedItem.objects.filter(session=s2026, movie=m2).exists()


def test_toggle_track_dates_and_delete_session(owner, make_list, make_movie) -> None:
    lst = make_list(owner, "Annual", movies=[make_movie(1)])
    c = _as(owner)
    session = WatchSession.objects.create(user=owner, list=lst, name="Run 1", track_dates=False)

    r = c.post(f"/lists/watch/{session.pk}/track-dates/")
    assert r.status_code == 302
    session.refresh_from_db()
    assert session.track_dates is True

    r_del = c.post(f"/lists/watch/{session.pk}/delete/")
    assert r_del.status_code == 302
    assert not WatchSession.objects.filter(pk=session.pk).exists()


def test_watch_sessions_are_private_and_enforce_list_access(
    owner, viewer, make_list, make_movie
) -> None:
    m = make_movie(1, "Film")
    pub = make_list(owner, "Public", movies=[m])
    priv = make_list(owner, "Private", visibility=V.PRIVATE, movies=[m])
    unl = make_list(owner, "Unlisted", visibility=V.UNLISTED, movies=[m])

    # Anonymous never sees watch UI and cannot create sessions.
    assert "watch_create" not in Client().get(pub.get_absolute_url()).content.decode()
    assert Client().post(f"/lists/{pub.short_id}/watch/").status_code == 302

    vc = _as(viewer)
    # Viewer cannot create a watch session on someone else's private list or unlisted without token.
    assert vc.post(f"/lists/{priv.short_id}/watch/").status_code == 404
    assert vc.post(f"/lists/{unl.short_id}/watch/").status_code == 404
    # Viewer CAN create one on an unlisted list when supplying its share token.
    assert (
        vc.post(f"/lists/{unl.short_id}/watch/", {"share_token": unl.share_token}).status_code
        == 302
    )

    # Owner's watch session is invisible to viewer and viewer gets 404 on every mutation.
    owner_session = WatchSession.objects.create(user=owner, list=pub, name="Owner Secret Run")
    WatchedItem.objects.create(session=owner_session, movie=m, watched_on=date(2026, 12, 1))
    assert "Owner Secret Run" not in vc.get(pub.get_absolute_url()).content.decode()
    assert (
        vc.post(f"/lists/watch/{owner_session.pk}/toggle/", {"movie_id": m.pk}).status_code == 404
    )
    assert (
        vc.post(
            f"/lists/watch/{owner_session.pk}/date/",
            {"movie_id": m.pk, "watched_on": "2026-12-01"},
        ).status_code
        == 404
    )
    assert vc.post(f"/lists/watch/{owner_session.pk}/track-dates/").status_code == 404
    assert vc.post(f"/lists/watch/{owner_session.pk}/delete/").status_code == 404
    assert WatchSession.objects.filter(pk=owner_session.pk).exists()


def test_watch_sessions_included_in_gdpr_export_and_deleted_with_account(
    owner, viewer, make_list, make_movie
) -> None:
    m = make_movie(603, "The Matrix")
    pub = make_list(owner, "Sci-Fi", movies=[m])
    s = WatchSession.objects.create(user=viewer, list=pub, name="2026 Rewatch", track_dates=True)
    WatchedItem.objects.create(session=s, movie=m, watched_on=date(2026, 12, 7))

    export = gdpr.build_export(viewer)
    assert export["watch_checklists"] == [
        {
            "name": "2026 Rewatch",
            "track_dates": True,
            "created_at": s.created_at.isoformat(),
            "list": "Sci-Fi",
            "entries": [
                {
                    "tmdb_id": 603,
                    "title": "The Matrix",
                    "watched_on": "2026-12-07",
                    "created_at": WatchedItem.objects.get(session=s).created_at.isoformat(),
                }
            ],
        }
    ]

    # If the other user makes their list private, its title is masked in viewer's export.
    pub.visibility = V.PRIVATE
    pub.save()
    assert gdpr.build_export(viewer)["watch_checklists"][0]["list"] == "(no longer public)"

    # Deleting viewer's account removes their watch sessions and entries.
    gdpr.delete_account(viewer)
    assert not WatchSession.objects.filter(pk=s.pk).exists()
    assert not WatchedItem.objects.filter(session_id=s.pk).exists()


def test_watch_toggle_ignores_bogus_or_oversized_share_token(
    owner, viewer, make_list, make_movie
) -> None:
    m = make_movie(603, "The Matrix")
    pub = make_list(owner, "Sci-Fi", movies=[m])
    s = WatchSession.objects.create(user=viewer, list=pub, name="Watch")
    vc = Client()
    vc.force_login(viewer)
    oversized = "x" * 100
    r = vc.post(
        f"/lists/watch/{s.pk}/toggle/",
        {"movie_id": m.pk, "share_token": oversized},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert oversized not in r.content.decode()
    s.refresh_from_db()
    assert s.via_token == ""
