"""Tests for movie list display views, persistence, summaries, and grouping."""

from datetime import date

import pytest
from django.urls import reverse

from thelist.catalog.models import Movie
from thelist.lists import access, view_modes
from thelist.lists.models import ListItem, MovieList, WatchedItem, WatchSession


def _make_movie(
    tmdb_id: int,
    title: str,
    *,
    release_date: date | None = None,
    runtime: int | None = None,
    genres: list[str] | None = None,
    tagline: str = "",
    overview: str = "",
) -> Movie:
    return Movie.objects.create(
        tmdb_id=tmdb_id,
        title=title,
        release_date=release_date,
        runtime=runtime,
        genres=genres or [],
        tagline=tagline,
        overview=overview,
    )


def _sample_list(user) -> tuple[MovieList, list[ListItem]]:
    lst = MovieList.objects.create(
        owner=user,
        title="Holiday Classics",
        visibility=MovieList.Visibility.PUBLIC,
    )
    m1 = _make_movie(
        9101,
        "Die Hard",
        release_date=date(1988, 7, 15),
        runtime=132,
        genres=["Action", "Thriller"],
        tagline="Forty stories of sheer adventure.",
        overview="NYPD cop John McClane visits Los Angeles for Christmas.",
    )
    m2 = _make_movie(
        9102,
        "Elf",
        release_date=date(2003, 11, 7),
        runtime=97,
        genres=["Comedy", "Family"],
        overview="Raised as an oversized elf, Buddy travels to New York.",
    )
    m3 = _make_movie(
        9103,
        "The Holdovers",
        release_date=date(2023, 10, 27),
        runtime=133,
        genres=["Drama", "Comedy"],
        overview="A cranky history teacher stays on campus over Christmas break.",
    )
    m4 = _make_movie(
        9104,
        "Mystery Short",
        release_date=None,
        runtime=None,
        genres=[],
    )
    items = [
        ListItem.objects.create(
            list=lst, movie=m1, position=0, note="Essential Christmas viewing."
        ),
        ListItem.objects.create(list=lst, movie=m2, position=1),
        ListItem.objects.create(list=lst, movie=m3, position=2, note="Instant modern classic."),
        ListItem.objects.create(list=lst, movie=m4, position=3),
    ]
    return lst, items


def test_format_runtime_variants():
    assert view_modes.format_runtime(None) == ""
    assert view_modes.format_runtime(0) == ""
    assert view_modes.format_runtime(45) == "45m"
    assert view_modes.format_runtime(120) == "2h"
    assert view_modes.format_runtime(132) == "2h 12m"


@pytest.mark.django_db
@pytest.mark.parametrize("mode", sorted(access.VALID_VIEWS))
def test_all_view_modes_render_with_items_and_empty(client, user, mode):
    lst, _items = _sample_list(user)
    resp = client.get(f"{lst.get_absolute_url()}?view={mode}")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert f'data-view="{mode}"' in body
    assert "Die Hard" in body
    assert "The Holdovers" in body
    # Anonymous visitors must never get drag handles or Sortable in any view.
    assert "drag-handle" not in body
    assert "sortable.min" not in body

    empty = MovieList.objects.create(
        owner=user, title="Empty List", visibility=MovieList.Visibility.PUBLIC
    )
    empty_resp = client.get(f"{empty.get_absolute_url()}?view={mode}")
    assert empty_resp.status_code == 200
    assert "No movies in this list yet." in empty_resp.content.decode()


@pytest.mark.django_db
def test_standard_default_view_displays_synopsis_tagline_genres_runtime(client, user):
    assert "expanded" not in access.VALID_VIEWS
    assert [key for key, _ in access.VIEW_OPTIONS] == [
        "standard",
        "condensed",
        "posters",
        "table",
        "grouped",
    ]
    lst, _ = _sample_list(user)
    for suffix in ("", "?view=standard"):
        resp = client.get(f"{lst.get_absolute_url()}{suffix}")
        assert resp.status_code == 200
        body = resp.content.decode()
        assert 'data-view="standard"' in body
        assert 'data-list-view-link="expanded"' not in body
        assert "Forty stories of sheer adventure." in body
        assert "NYPD cop John McClane visits Los Angeles for Christmas." in body
        assert "Thriller" in body
        assert "2h 12m" in body
        assert "Essential Christmas viewing." in body


@pytest.mark.django_db
def test_legacy_expanded_view_aliases_to_standard(client, user):
    assert access.clean_view("expanded") == "standard"
    lst, _ = _sample_list(user)

    # Even with another saved preference cookie, ?view=expanded maps to standard and updates cookie.
    client.cookies[access.LIST_VIEW_COOKIE] = "posters"
    resp = client.get(f"{lst.get_absolute_url()}?view=expanded")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert 'data-view="standard"' in body
    assert "Forty stories of sheer adventure." in body
    assert resp.cookies[access.LIST_VIEW_COOKIE].value == "standard"

    # Existing legacy cookie tl_list_view=expanded resolves cleanly to standard.
    client.cookies[access.LIST_VIEW_COOKIE] = "expanded"
    from_cookie = client.get(lst.get_absolute_url())
    assert from_cookie.status_code == 200
    assert 'data-view="standard"' in from_cookie.content.decode()
    assert "private" in from_cookie.get("Cache-Control", "")


@pytest.mark.django_db
def test_table_view_displays_columns_and_total_runtime_summary(client, user):
    lst, _ = _sample_list(user)
    resp = client.get(f"{lst.get_absolute_url()}?view=table")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "<table" in body
    # 132 + 97 + 133 = 362 minutes = 6h 2m (3/4 known)
    assert "6h 2m" in body
    assert "3/4 known" in body


@pytest.mark.django_db
def test_grouped_view_by_decade_when_no_watch_session(client, user):
    lst, _ = _sample_list(user)
    resp = client.get(f"{lst.get_absolute_url()}?view=grouped")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "Grouped by release decade" in body
    assert "2020s" in body
    assert "2000s" in body
    assert "1980s" in body
    assert "Unknown year" in body
    # Default order is newest decade first, Unknown last.
    assert (
        body.index("2020s") < body.index("2000s") < body.index("1980s") < body.index("Unknown year")
    )

    asc = client.get(f"{lst.get_absolute_url()}?view=grouped&sort=year_asc")
    asc_body = asc.content.decode()
    assert (
        asc_body.index("1980s")
        < asc_body.index("2000s")
        < asc_body.index("2020s")
        < asc_body.index("Unknown year")
    )


@pytest.mark.django_db
def test_grouped_view_by_watch_status_when_session_active(client, user):
    lst, items = _sample_list(user)
    session = WatchSession.objects.create(user=user, list=lst, name="Christmas 2026")
    WatchedItem.objects.create(session=session, movie=items[0].movie)
    client.force_login(user)

    resp = client.get(f"{lst.get_absolute_url()}?view=grouped")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "Grouped by watch status" in body
    assert "Christmas 2026" in body
    items_html = body.split('id="list-items"', 1)[1]
    assert 'id="group-heading-unwatched"' in items_html
    assert 'id="group-heading-watched"' in items_html
    # Unwatched items (Elf 97m + Holdovers 133m = 230m = 3h 50m) appear before Watched (Die Hard).
    unwatched_idx = items_html.index('id="group-heading-unwatched"')
    watched_idx = items_html.index('id="group-heading-watched"')
    assert unwatched_idx < items_html.index("Elf") < watched_idx < items_html.index("Die Hard")
    assert "3h 50m" in items_html


@pytest.mark.django_db
def test_view_preference_remembered_across_lists_and_clean_for_anonymous_default(client, user):
    lst1, _ = _sample_list(user)
    lst2 = MovieList.objects.create(
        owner=user, title="Second List", visibility=MovieList.Visibility.PUBLIC
    )

    # Plain visit without ?view= defaults to standard and sets no view cookie.
    plain = client.get(lst1.get_absolute_url())
    assert plain.status_code == 200
    assert 'data-view="standard"' in plain.content.decode()
    assert access.LIST_VIEW_COOKIE not in plain.cookies
    assert "private" not in plain.get("Cache-Control", "")

    # Switching via ?view=posters sets the preference cookie and marks private.
    picked = client.get(f"{lst1.get_absolute_url()}?view=posters")
    assert picked.status_code == 200
    assert 'data-view="posters"' in picked.content.decode()
    cookie = picked.cookies[access.LIST_VIEW_COOKIE]
    assert cookie.value == "posters"
    assert cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert "private" in picked.get("Cache-Control", "")

    # Visiting another list without ?view= automatically uses the remembered view.
    remembered = client.get(lst2.get_absolute_url())
    assert remembered.status_code == 200
    assert 'data-view="posters"' in remembered.content.decode()
    assert "private" in remembered.get("Cache-Control", "")

    # Switching back to standard updates the remembered cookie.
    reset = client.get(f"{lst2.get_absolute_url()}?view=standard")
    assert reset.cookies[access.LIST_VIEW_COOKIE].value == "standard"
    assert 'data-view="standard"' in client.get(lst1.get_absolute_url()).content.decode()


@pytest.mark.django_db
def test_invalid_view_query_ignored_and_not_persisted(client, user):
    lst, _ = _sample_list(user)
    resp = client.get(f"{lst.get_absolute_url()}?view=nonexistent")
    assert resp.status_code == 200
    assert 'data-view="standard"' in resp.content.decode()
    assert access.LIST_VIEW_COOKIE not in resp.cookies


@pytest.mark.django_db
def test_htmx_view_switch_returns_partial_and_preserves_sort(client, user):
    lst, _ = _sample_list(user)
    resp = client.get(
        f"{lst.get_absolute_url()}?sort=title_asc&view=condensed",
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="list-view",
    )
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "<html" not in body.lower()
    assert 'data-view="condensed"' in body
    assert '<option value="title_asc" selected>' in body
    assert resp.cookies[access.LIST_VIEW_COOKIE].value == "condensed"


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["standard", "condensed", "posters", "table"])
def test_owner_drag_reorder_preserves_active_view_mode(client, user, mode):
    lst, items = _sample_list(user)
    client.force_login(user)

    page = client.get(f"{lst.get_absolute_url()}?view={mode}")
    assert page.status_code == 200
    page_body = page.content.decode()
    assert "drag-handle" in page_body
    assert f'data-view="{mode}"' in page_body

    new_ids = [str(items[2].pk), str(items[0].pk), str(items[1].pk), str(items[3].pk)]
    resp = client.post(
        reverse("lists:item_order", kwargs={"short_id": lst.short_id}),
        {"item": new_ids, "mode": "view", "list_view": mode},
        HTTP_HX_REQUEST="true",
    )
    assert resp.status_code == 200
    body = resp.content.decode()
    assert f'data-view="{mode}"' in body
    if mode == "table":
        assert "<table" in body
    assert body.index("The Holdovers") < body.index("Die Hard")


@pytest.mark.django_db
def test_watch_toggle_preserves_layout_variant(client, user):
    lst, items = _sample_list(user)
    session = WatchSession.objects.create(user=user, list=lst, name="2026", track_dates=True)
    client.force_login(user)

    for layout in ("inline", "card", "default"):
        resp = client.post(
            reverse("lists:watch_toggle", kwargs={"session_id": session.pk}),
            {"movie_id": str(items[0].movie_id), "layout": layout},
            HTTP_HX_REQUEST="true",
        )
        assert resp.status_code == 200
        assert f'data-watch-layout="{layout}"' in resp.content.decode()
