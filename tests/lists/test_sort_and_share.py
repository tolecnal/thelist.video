"""Tests for list view sorting, owner view drag-and-drop reorder, and dynamic grid sharing."""

import io
from datetime import date, timedelta
from pathlib import Path

import pytest
from django.test import Client
from django.utils import timezone
from PIL import Image

from thelist.lists import moderation, og, tasks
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


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(user)
    return c


def _titles_in_order(html: str, titles: list[str]) -> list[str]:
    list_section = html.split('id="list-items"', 1)[1]
    return sorted(titles, key=lambda t: list_section.index(t))


def test_list_view_sorting_options(owner, make_list, make_movie) -> None:
    a = make_movie(1, "Zebra", release_date=date(2020, 1, 1), runtime=90)
    b = make_movie(2, "Alpha", release_date=date(1995, 5, 1), runtime=150)
    c = make_movie(3, "Middle", release_date=date(2024, 6, 1), runtime=120)
    lst = make_list(owner, "Sortable", movies=[a, b, c])
    now = timezone.now()
    ListItem.objects.filter(list=lst, movie=a).update(added_at=now - timedelta(days=3))
    ListItem.objects.filter(list=lst, movie=b).update(added_at=now - timedelta(days=1))
    ListItem.objects.filter(list=lst, movie=c).update(added_at=now - timedelta(days=2))
    names = ["Zebra", "Alpha", "Middle"]
    url = lst.get_absolute_url()

    assert _titles_in_order(Client().get(url).content.decode(), names) == [
        "Zebra",
        "Alpha",
        "Middle",
    ]
    assert _titles_in_order(Client().get(url + "?sort=title_asc").content.decode(), names) == [
        "Alpha",
        "Middle",
        "Zebra",
    ]
    assert _titles_in_order(Client().get(url + "?sort=title_desc").content.decode(), names) == [
        "Zebra",
        "Middle",
        "Alpha",
    ]
    assert _titles_in_order(Client().get(url + "?sort=year_desc").content.decode(), names) == [
        "Middle",
        "Zebra",
        "Alpha",
    ]
    assert _titles_in_order(Client().get(url + "?sort=year_asc").content.decode(), names) == [
        "Alpha",
        "Zebra",
        "Middle",
    ]
    assert _titles_in_order(Client().get(url + "?sort=added_desc").content.decode(), names) == [
        "Alpha",
        "Middle",
        "Zebra",
    ]
    assert _titles_in_order(Client().get(url + "?sort=runtime_desc").content.decode(), names) == [
        "Alpha",
        "Middle",
        "Zebra",
    ]
    # Unknown sort falls back to custom order.
    assert _titles_in_order(Client().get(url + "?sort=bogus").content.decode(), names) == [
        "Zebra",
        "Alpha",
        "Middle",
    ]


def test_sort_htmx_returns_partial_view(owner, make_list, make_movie) -> None:
    lst = make_list(owner, "Partial", movies=[make_movie(1, "B"), make_movie(2, "A")])
    r = Client().get(
        lst.get_absolute_url() + "?sort=title_asc",
        headers={"HX-Request": "true", "HX-Target": "list-view"},
    )
    html = r.content.decode()
    assert r.status_code == 200
    assert 'id="list-view"' in html
    assert "<html" not in html


def test_owner_gets_drag_and_drop_on_view_page_only_in_custom_sort(
    owner, make_user, make_list, make_movie
) -> None:
    lst = make_list(owner, "Drag View", movies=[make_movie(1, "One"), make_movie(2, "Two")])
    url = lst.get_absolute_url()

    # Owner in default custom sort sees drag handles, sortableList, and sortable.min.js.
    owner_html = _as(owner).get(url).content.decode()
    assert 'x-data="sortableList"' in owner_html
    assert 'data-mode="view"' in owner_html
    assert 'class="drag-handle' in owner_html
    assert "sortable.min.js" in owner_html

    # Owner in non-custom sort gets "Save as custom order" button instead of drag handles.
    sorted_html = _as(owner).get(url + "?sort=title_asc").content.decode()
    assert "Save as custom order" in sorted_html
    assert 'class="drag-handle' not in sorted_html

    # Non-owner visitor never gets drag handles or sortable.min.js.
    visitor_html = _as(make_user("visitor@example.com")).get(url).content.decode()
    assert 'class="drag-handle' not in visitor_html
    assert "sortable.min.js" not in visitor_html


def test_view_mode_reorder_saves_order_and_returns_view_items(owner, make_list, make_movie) -> None:
    lst = make_list(owner, "Reorder View", movies=[make_movie(1, "First"), make_movie(2, "Second")])
    ids = list(lst.items.values_list("pk", flat=True))
    r = _as(owner).post(
        f"/lists/{lst.short_id}/items/order/",
        {"item": list(reversed(ids)), "mode": "view"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    html = r.content.decode()
    assert 'data-mode="view"' in html
    assert "Save note" not in html  # view mode, not full edit mode
    assert list(lst.items.values_list("movie__tmdb_id", flat=True)) == [2, 1]


@pytest.mark.parametrize("grid", ["fan", "3x1", "2x2", "3x2", "4x2", "3x3", "4x4"])
def test_render_all_grid_share_cards(owner, make_list, make_movie, grid) -> None:
    movies = [make_movie(i, f"Film {i}") for i in range(1, 18)]
    lst = make_list(owner, "Grid Showcase", movies=movies)
    data = og.render_og(lst, grid=grid)
    img = Image.open(io.BytesIO(data))
    assert img.format == "JPEG"
    assert img.size == (1200, 630)


def test_card_endpoint_renders_variants_without_storing_them(
    owner, make_list, make_movie, _media
) -> None:
    lst = make_list(owner, "Card Test", movies=[make_movie(i) for i in range(1, 10)])
    for query in ("grid=3x3", "grid=6x6&ratio=story&ranks=1", "grid=fan&title=0"):
        r = Client().get(lst.get_absolute_url() + "card.jpg?" + query)
        assert r.status_code == 200
        assert r["Content-Type"] == "image/jpeg"
        assert r["X-Content-Type-Options"] == "nosniff"
    img = Image.open(io.BytesIO(Client().get(lst.get_absolute_url() + "card.jpg?grid=3x3").content))
    assert img.size == (1200, 630)
    # Anonymous requests must not be able to fill MEDIA_ROOT with card variants.
    assert list((_media / "og").glob(f"{lst.short_id}-*")) == []

    # Download flag sets attachment header.
    dl = Client().get(lst.get_absolute_url() + "card.jpg?grid=2x2&download=1")
    assert dl.status_code == 200
    assert 'attachment; filename="card-test-2x2.jpg"' in dl["Content-Disposition"]


def test_card_endpoint_enforces_visibility_and_moderation(owner, make_user, make_list) -> None:
    priv = make_list(owner, "Secret", visibility=V.PRIVATE)
    assert _as(owner).get(priv.get_absolute_url() + "card.jpg?grid=3x3").status_code == 404
    assert Client().get(priv.get_absolute_url() + "card.jpg?grid=3x3").status_code == 404
    assert Client().get(priv.share_url() + "card.jpg?grid=3x3").status_code == 404

    unl = make_list(owner, "Unlisted", visibility=V.UNLISTED)
    assert Client().get(unl.get_absolute_url() + "card.jpg?grid=2x2").status_code == 404
    r = Client().get(unl.share_url() + "card.jpg?grid=2x2")
    assert r.status_code == 200
    assert r["X-Robots-Tag"] == "noindex, nofollow"
    assert "no-store" in r["Cache-Control"]

    pub = make_list(owner, "Moderated", visibility=V.PUBLIC)
    moderation.hide_list(pub, "policy")
    assert Client().get(pub.get_absolute_url() + "card.jpg?grid=3x1").status_code == 404
    assert _as(owner).get(pub.get_absolute_url() + "card.jpg?grid=3x1").status_code == 404


def test_dynamic_grid_query_updates_og_meta_and_share_modal(owner, make_list, make_movie) -> None:
    lst = make_list(owner, "Cinema Wall", movies=[make_movie(i) for i in range(1, 10)])
    html = Client().get(lst.get_absolute_url() + "?grid=3x3").content.decode()
    assert (
        f'<meta property="og:url" content="http://testserver{lst.get_absolute_url()}?grid=3x3">'
        in html
    )
    assert f"{lst.get_absolute_url()}card.jpg?grid=3x3&amp;v=" in html
    assert 'x-data="shareModal"' in html
    assert 'x-ref="cols"' in html and 'x-ref="rows"' in html
    assert "Customize poster order in this grid" in html
    assert "Reset to list order" in html
    for grid in ("3x1", "2x2", "3x2", "4x2", "3x3", "4x4"):
        assert f'data-grid="{grid}"' in html
    for social in (
        "x.com/intent/tweet",
        "facebook.com/sharer",
        "bsky.app/intent",
        "reddit.com/submit",
    ):
        assert social in html


def test_adding_movies_busts_share_card_version_and_unversioned_is_no_cache(
    owner, make_list, make_movie
) -> None:
    movies = [make_movie(i, f"Movie {i}") for i in range(1, 13)]
    lst = make_list(owner, "Growing List", movies=movies[:6])
    v1 = og.list_card_version(lst)
    html1 = Client().get(lst.get_absolute_url()).content.decode()
    assert f'data-version="{v1}"' in html1
    assert html1.count("data-grid-item=") == 6

    # Unversioned card requests never get a stale 24h cache header; versioned ones do.
    unversioned = Client().get(lst.get_absolute_url() + "card.jpg?grid=3x3")
    assert "no-cache" in unversioned["Cache-Control"]
    versioned = Client().get(lst.get_absolute_url() + f"card.jpg?grid=3x3&v={v1}")
    assert "max-age=86400" in versioned["Cache-Control"]

    # Add 6 more movies (12 total): version changes and all 12 appear in the share tray.
    for pos, m in enumerate(movies[6:], start=6):
        ListItem.objects.create(list=lst, movie=m, position=pos)
    v2 = og.list_card_version(lst)
    assert v2 != v1
    html2 = Client().get(lst.get_absolute_url()).content.decode()
    assert f'data-version="{v2}"' in html2
    assert html2.count("data-grid-item=") == 12


@pytest.mark.parametrize("grid", ["1x1", "5x2", "6x6", "2x5"])
def test_custom_grid_sizes_render_and_validate(owner, make_list, make_movie, grid) -> None:
    lst = make_list(owner, "Custom Grid", movies=[make_movie(i) for i in range(1, 15)])
    r = Client().get(lst.get_absolute_url() + f"card.jpg?grid={grid}")
    assert r.status_code == 200
    img = Image.open(io.BytesIO(r.content))
    assert img.format == "JPEG" and img.size == (1200, 630)
    assert og.clean_grid(grid) == grid


@pytest.mark.parametrize("bad", ["0x2", "7x7", "3x0", "10x10", "bogus", "../etc"])
def test_invalid_custom_grid_falls_back_to_fan(bad) -> None:
    assert og.clean_grid(bad) == "fan"


def test_custom_item_order_in_grid_filters_foreign_and_avoids_disk_spam(
    owner, make_list, make_movie, _media
) -> None:
    movies = [make_movie(i, f"Film {i}") for i in range(1, 13)]
    foreign = make_movie(999, "Foreign Film")
    adult = make_movie(888, "Adult Film", is_adult=True)
    lst = make_list(owner, "Control Freak", movies=[*movies, adult])

    # Request custom order starting with movies 12, 11, 10, plus foreign & adult IDs.
    raw = f"12,11,{foreign.tmdb_id},{adult.tmdb_id},10,999999,bad"
    cleaned = og.clean_item_ids_for_list(lst, raw, grid="3x2")
    assert cleaned == [12, 11, 10]
    resolved = og.resolve_items(lst, limit=6, custom_tmdb_ids=cleaned)
    assert [it.movie.tmdb_id for it in resolved] == [12, 11, 10, 1, 2, 3]

    # Card renders cleanly without writing arbitrary permutation files to disk.
    r = Client().get(lst.get_absolute_url() + "card.jpg?grid=3x2&items=12,11,10,9,8,7")
    assert r.status_code == 200
    with Image.open(io.BytesIO(r.content)) as img:
        assert img.size == (1200, 630)
    assert not (_media / "og").exists() or list((_media / "og").iterdir()) == []

    # Page OG meta propagates both custom grid and custom items for social crawlers.
    html = Client().get(lst.get_absolute_url() + "?grid=3x2&items=12,11,10").content.decode()
    assert "grid=3x2&amp;items=12%2C11%2C10" in html
    assert "card.jpg?grid=3x2&amp;items=12%2C11%2C10&amp;v=" in html


def test_render_og_prunes_stale_cards_of_that_list_only(
    owner, make_list, make_movie, _media
) -> None:
    lst = make_list(owner, "Prune", movies=[make_movie(1)])
    og_dir = _media / "og"
    og_dir.mkdir(exist_ok=True)
    stale = og_dir / f"{lst.short_id}-3x3-landscape-abcdef123456.jpg"
    stale.write_bytes(b"old")
    other = og_dir / "zzzzzzzz-3x3-landscape-abcdef123456.jpg"
    other.write_bytes(b"other list")
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    assert lst.og_image and (_media / lst.og_image).exists()
    assert not stale.exists()
    assert other.exists()

    # Also when the preview itself is already current.
    stale.write_bytes(b"old")
    tasks.render_og(list_id=lst.pk)
    assert not stale.exists()
    assert (_media / lst.og_image).exists()


@pytest.mark.parametrize(
    ("setting", "suffix"),
    [("ratelimit.card", "card.jpg?grid=2x2"), ("ratelimit.list_export", "export/?format=csv")],
)
def test_cards_and_exports_have_their_own_rate_limit(
    owner, make_list, make_movie, _media, setting, suffix
) -> None:
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key=setting, defaults={"value": "2/m"})
    lst = make_list(owner, "Limited", movies=[make_movie(1)])
    c = Client()
    codes = [c.get(lst.get_absolute_url() + suffix).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
