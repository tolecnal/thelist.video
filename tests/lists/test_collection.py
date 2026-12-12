"""Tests for per-user physical/digital movie ownership (OwnedCopy) and /collection/."""

import json

import pytest
from django.core.cache import cache
from django.db import IntegrityError
from django.urls import reverse

from thelist.accounts import gdpr
from thelist.lists.models import MovieList, OwnedCopy

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


def test_user_show_owned_badges_defaults_false(make_user) -> None:  # type: ignore[no-untyped-def]
    user = make_user("default@example.com")
    assert user.show_owned_badges is False


def test_owned_copy_multiple_formats_and_uniqueness(user, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    uhd = OwnedCopy.objects.create(
        user=user,
        movie=movie,
        format=OwnedCopy.Format.UHD_4K,
        is_steelbook=True,
        is_collectors=True,
        note="25th Anniversary Steelbook",
    )
    dvd = OwnedCopy.objects.create(user=user, movie=movie, format=OwnedCopy.Format.DVD)
    assert uhd.get_format_display() == "4K UHD"
    assert dvd.get_format_display() == "DVD"
    assert OwnedCopy.objects.filter(user=user, movie=movie).count() == 2

    with pytest.raises(IntegrityError):
        OwnedCopy.objects.create(user=user, movie=movie, format=OwnedCopy.Format.UHD_4K)


def test_movie_page_toggle_formats_and_details(client, user, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")

    # Anonymous visitors see no ownership controls and receive zero cookies.
    anon = client.get(movie.get_absolute_url())
    assert anon.status_code == 200
    assert "In your collection" not in anon.content.decode()
    assert not anon.cookies

    client.force_login(user)
    page = client.get(movie.get_absolute_url())
    html = page.content.decode()
    assert "In your collection" in html
    assert "4K UHD" in html
    assert "Blu-ray" in html
    assert "LaserDisc" in html
    assert "Digital" in html

    toggle_url = reverse("lists:collection_toggle", kwargs={"tmdb_id": movie.tmdb_id})

    # Invalid format rejected cleanly.
    bad = client.post(toggle_url, {"format": "betamax"}, headers={"HX-Request": "true"})
    assert bad.status_code == 400

    # Toggle 4K UHD on via HTMX.
    r = client.post(toggle_url, {"format": "4k_uhd"}, headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "no-store" in r.get("Cache-Control", "")
    assert OwnedCopy.objects.filter(user=user, movie=movie, format="4k_uhd").exists()
    assert 'aria-pressed="true"' in r.content.decode()

    # Toggle Blu-ray on too (multi-format).
    r2 = client.post(toggle_url, {"format": "bluray"}, headers={"HX-Request": "true"})
    assert r2.status_code == 200
    assert OwnedCopy.objects.filter(user=user, movie=movie).count() == 2

    # Save edition flags + note on the 4K UHD copy.
    details_url = reverse("lists:collection_details", kwargs={"tmdb_id": movie.tmdb_id})
    r3 = client.post(
        details_url,
        {
            "format": "4k_uhd",
            "is_steelbook": "on",
            "is_collectors": "on",
            "note": "Criterion #104",
        },
        headers={"HX-Request": "true"},
    )
    assert r3.status_code == 200
    copy = OwnedCopy.objects.get(user=user, movie=movie, format="4k_uhd")
    assert copy.is_steelbook is True
    assert copy.is_collectors is True
    assert copy.note == "Criterion #104"
    body = r3.content.decode()
    assert "Steelbook" in body
    assert "Collector" in body
    assert "Criterion #104" in body

    # Toggle Blu-ray back off.
    r4 = client.post(toggle_url, {"format": "bluray"}, headers={"HX-Request": "true"})
    assert r4.status_code == 200
    assert not OwnedCopy.objects.filter(user=user, movie=movie, format="bluray").exists()
    assert OwnedCopy.objects.filter(user=user, movie=movie, format="4k_uhd").exists()


def test_toggle_rejects_adult_and_missing_movies(client, user, make_movie) -> None:  # type: ignore[no-untyped-def]
    adult = make_movie(99999, "Hidden")
    adult.is_adult = True
    adult.save(update_fields=["is_adult"])
    client.force_login(user)

    r_adult = client.post(
        reverse("lists:collection_toggle", kwargs={"tmdb_id": adult.tmdb_id}),
        {"format": "dvd"},
    )
    assert r_adult.status_code == 404

    r_missing = client.post(
        reverse("lists:collection_toggle", kwargs={"tmdb_id": 888888}),
        {"format": "dvd"},
    )
    assert r_missing.status_code == 404


def test_public_list_badges_require_owner_opt_in(client, make_user, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    owner = make_user("collector@example.com")
    visitor = make_user("visitor@example.com")
    movie = make_movie(603, "The Matrix")
    lst = make_list(
        owner, "Sci-Fi Classics", visibility=MovieList.Visibility.PUBLIC, movies=[movie]
    )
    OwnedCopy.objects.create(
        user=owner,
        movie=movie,
        format=OwnedCopy.Format.UHD_4K,
        is_steelbook=True,
        note="Steelbook edition",
    )

    # Default show_owned_badges=False: anonymous visitor does NOT see owner's badges.
    r_anon = client.get(lst.get_absolute_url())
    assert r_anon.status_code == 200
    assert "4K UHD" not in r_anon.content.decode()
    assert not r_anon.cookies

    # Owner viewing their own list DOES see their own badges even when public opt-in is off.
    client.force_login(owner)
    r_owner = client.get(lst.get_absolute_url())
    assert "4K UHD" in r_owner.content.decode()
    assert "Steelbook" in r_owner.content.decode()

    # Visitor signed in with their own copy sees their own format (DVD), NOT owner's 4K UHD.
    OwnedCopy.objects.create(user=visitor, movie=movie, format=OwnedCopy.Format.DVD)
    client.force_login(visitor)
    r_vis_before = client.get(lst.get_absolute_url())
    html_before = r_vis_before.content.decode()
    assert "DVD" in html_before
    assert "4K UHD" not in html_before

    # Owner opts in via Account Settings.
    client.force_login(owner)
    r_save = client.post(
        reverse("accounts:settings"),
        {"display_name": "Collector", "watch_region": "", "show_owned_badges": "on"},
    )
    assert r_save.status_code == 302
    owner.refresh_from_db()
    assert owner.show_owned_badges is True

    # Now anonymous visitor sees owner's badges across all view modes.
    client.logout()
    for mode in ("standard", "condensed", "posters", "table", "grouped"):
        r_mode = client.get(f"{lst.get_absolute_url()}?view={mode}")
        assert r_mode.status_code == 200
        assert "4K UHD" in r_mode.content.decode(), mode


def test_list_editor_quick_toggle(client, user, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(603, "The Matrix")
    lst = make_list(user, "Shelf", movies=[movie])
    client.force_login(user)

    edit_page = client.get(lst.get_absolute_url() + "edit/")
    assert edit_page.status_code == 200
    assert "4K UHD" in edit_page.content.decode()

    r = client.post(
        reverse("lists:collection_toggle", kwargs={"tmdb_id": movie.tmdb_id}),
        {"format": "vhs", "context": "editor"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert 'aria-pressed="true"' in r.content.decode()
    assert OwnedCopy.objects.filter(user=user, movie=movie, format="vhs").exists()


def test_collection_page_filters_stats_privacy_and_remove(  # type: ignore[no-untyped-def]
    client, make_user, make_movie
) -> None:
    alice = make_user("alice@example.com")
    bob = make_user("bob@example.com")
    m1 = make_movie(603, "The Matrix")
    m2 = make_movie(11, "Star Wars")
    c1 = OwnedCopy.objects.create(
        user=alice,
        movie=m1,
        format=OwnedCopy.Format.UHD_4K,
        is_steelbook=True,
        note="4K Steelbook",
    )
    OwnedCopy.objects.create(user=alice, movie=m1, format=OwnedCopy.Format.DIGITAL)
    OwnedCopy.objects.create(
        user=alice, movie=m2, format=OwnedCopy.Format.LASERDISC, is_collectors=True
    )
    bobs_copy = OwnedCopy.objects.create(user=bob, movie=m2, format=OwnedCopy.Format.DVD)

    # Requires login.
    r_anon = client.get(reverse("lists:collection"))
    assert r_anon.status_code == 302

    client.force_login(alice)
    r = client.get(reverse("lists:collection"))
    assert r.status_code == 200
    assert r["X-Robots-Tag"] == "noindex, nofollow"
    assert "no-store" in r["Cache-Control"]
    html = r.content.decode()
    assert "The Matrix" in html and "Star Wars" in html
    assert "4K Steelbook" in html

    # Filter by format.
    r_fmt = client.get(reverse("lists:collection") + "?format=laserdisc")
    html_fmt = r_fmt.content.decode()
    assert "Star Wars" in html_fmt and "The Matrix" not in html_fmt

    # Filter by special edition.
    r_sb = client.get(reverse("lists:collection") + "?special=steelbook")
    html_sb = r_sb.content.decode()
    assert "The Matrix" in html_sb and "Star Wars" not in html_sb

    # Search by title.
    r_q = client.get(reverse("lists:collection") + "?q=Matrix")
    html_q = r_q.content.decode()
    assert "The Matrix" in html_q and "Star Wars" not in html_q

    # Cannot delete another user's copy.
    r_other = client.post(reverse("lists:collection_remove", kwargs={"copy_id": bobs_copy.pk}))
    assert r_other.status_code == 404
    assert OwnedCopy.objects.filter(pk=bobs_copy.pk).exists()

    # Can delete own copy.
    r_del = client.post(reverse("lists:collection_remove", kwargs={"copy_id": c1.pk}))
    assert r_del.status_code == 302
    assert not OwnedCopy.objects.filter(pk=c1.pk).exists()


def test_gdpr_export_and_account_delete_include_owned_copies(  # type: ignore[no-untyped-def]
    make_user, make_movie
) -> None:
    alice = make_user("alice-gdpr@example.com")
    alice.show_owned_badges = True
    alice.save(update_fields=["show_owned_badges"])
    bob = make_user("bob-gdpr@example.com")
    movie = make_movie(603, "The Matrix")
    OwnedCopy.objects.create(
        user=alice,
        movie=movie,
        format=OwnedCopy.Format.BLURAY,
        is_steelbook=True,
        note="Mondo Steelbook",
    )
    OwnedCopy.objects.create(user=bob, movie=movie, format=OwnedCopy.Format.VHS, note="Bob tape")

    data = gdpr.build_export(alice)
    assert data["profile"]["show_owned_badges"] is True
    assert len(data["owned_copies"]) == 1
    entry = data["owned_copies"][0]
    assert entry["tmdb_id"] == 603
    assert entry["title"] == "The Matrix"
    assert entry["format"] == "bluray"
    assert entry["format_label"] == "Blu-ray"
    assert entry["is_steelbook"] is True
    assert entry["is_collectors"] is False
    assert entry["note"] == "Mondo Steelbook"

    blob = json.dumps(data)
    assert "Bob tape" not in blob
    assert "session" not in blob.lower()

    gdpr.delete_account(alice)
    assert not OwnedCopy.objects.filter(user_id=alice.pk).exists()
    assert OwnedCopy.objects.filter(user=bob).count() == 1


def test_editor_toggle_ignores_non_ascii_digit_item_id(client, user, make_movie) -> None:  # type: ignore[no-untyped-def]
    """'²'.isdigit() is True but int('²') raises: a bad item_id must not be a 500."""
    movie = make_movie(603, "The Matrix")
    client.force_login(user)
    r = client.post(
        reverse("lists:collection_toggle", kwargs={"tmdb_id": movie.tmdb_id}),
        {"format": "vhs", "context": "editor", "item_id": "²"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert OwnedCopy.objects.filter(user=user, movie=movie, format="vhs").exists()


def test_export_includes_copies_of_movies_later_marked_adult(user, make_movie) -> None:  # type: ignore[no-untyped-def]
    """The GDPR export holds all of the user's data, even for movies hidden from pages."""
    movie = make_movie(603, "The Matrix")
    OwnedCopy.objects.create(user=user, movie=movie, format=OwnedCopy.Format.DVD, note="shelf 2")
    movie.is_adult = True
    movie.save(update_fields=["is_adult"])

    copies = gdpr.build_export(user)["owned_copies"]
    assert [(c["tmdb_id"], c["format"], c["note"]) for c in copies] == [(603, "dvd", "shelf 2")]
