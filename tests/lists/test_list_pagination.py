"""List pages show 100 movies at a time to visitors, with "Show more" (security review H2)."""

import re
from datetime import date

import pytest
from django.core.cache import cache
from django.test import Client

from thelist.lists.models import WatchSession

pytestmark = pytest.mark.django_db
MORE = {"HX-Request": "true", "HX-Trigger": "list-more-link"}


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> None:
    cache.clear()


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def big(owner, make_list, make_movie):  # type: ignore[no-untyped-def]
    """130 movies; 1990s for the first 60, 2000s for the rest (grouped view)."""
    movies = [
        make_movie(i, release_date=date(1995 if i <= 60 else 2005, 1, 1)) for i in range(1, 131)
    ]
    return make_list(owner, "Big one", movies=movies)


def _item_ids(html: str) -> list[int]:
    return [int(n) for n in re.findall(r'id="item-(\d+)"', html)]


def _pks(lst, start: int, stop: int) -> list[int]:  # type: ignore[no-untyped-def]
    return list(lst.items.order_by("position").values_list("pk", flat=True)[start:stop])


def test_visitors_see_the_first_hundred(big) -> None:  # type: ignore[no-untyped-def]
    html = Client().get(big.get_absolute_url()).content.decode()
    assert _item_ids(html) == _pks(big, 0, 100)
    link = re.search(r'<a id="list-more-link"[^>]*href="([^"]+)"', html)
    assert link and "page=2" in link.group(1)
    assert "30 more" in html


def test_show_more_appends_the_next_page(big) -> None:  # type: ignore[no-untyped-def]
    r = Client().get(big.get_absolute_url(), {"page": "2"}, headers=MORE)
    html = r.content.decode()
    assert r.status_code == 200
    assert "<html" not in html and 'id="list-view"' not in html
    assert _item_ids(html) == _pks(big, 100, 130)
    assert re.search(r'id="list-more"[^>]*hx-swap-oob', html)
    assert "list-more-link" not in html  # the last page
    assert ">101<" in html.replace(" ", "").replace("\n", "")  # ranks carry on


def test_page_two_without_javascript(big) -> None:  # type: ignore[no-untyped-def]
    html = Client().get(big.get_absolute_url(), {"page": "2"}).content.decode()
    assert "<html" in html
    assert _item_ids(html) == _pks(big, 100, 130)


@pytest.mark.parametrize("page", ["0", "-1", "abc", "9" * 5000, "999"])
def test_odd_page_numbers(big, page: str) -> None:  # type: ignore[no-untyped-def]
    r = Client().get(big.get_absolute_url(), {"page": page})
    assert r.status_code == 200
    assert len(_item_ids(r.content.decode())) in (30, 100)


def test_owner_sees_every_movie(big, owner) -> None:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(owner)
    html = c.get(big.get_absolute_url()).content.decode()
    assert len(_item_ids(html)) == 130
    assert "list-more-link" not in html


def test_small_list_has_no_more_link(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, movies=[make_movie(i) for i in range(1, 6)])
    html = Client().get(lst.get_absolute_url()).content.decode()
    assert len(_item_ids(html)) == 5 and "list-more-link" not in html


def test_more_link_keeps_view_and_sort(big) -> None:  # type: ignore[no-untyped-def]
    html = Client().get(big.get_absolute_url(), {"view": "posters", "sort": "title_asc"}).content
    link = re.search(r'<a id="list-more-link"[^>]*href="([^"]+)"', html.decode())
    assert link
    url = link.group(1).replace("&amp;", "&")
    assert "view=posters" in url and "sort=title_asc" in url and "page=2" in url


@pytest.mark.parametrize("view", ["standard", "condensed", "posters", "expanded", "table"])
def test_every_view_pages(big, view: str) -> None:  # type: ignore[no-untyped-def]
    first = Client().get(big.get_absolute_url(), {"view": view}).content.decode()
    assert len(_item_ids(first)) == 100
    more = Client().get(big.get_absolute_url(), {"view": view, "page": "2"}, headers=MORE)
    assert _item_ids(more.content.decode()) == _pks(big, 100, 130)


def test_table_more_targets_the_rows(big) -> None:  # type: ignore[no-untyped-def]
    html = Client().get(big.get_absolute_url(), {"view": "table"}).content.decode()
    assert 'hx-target="#list-items tbody"' in html
    more = Client().get(big.get_absolute_url(), {"view": "table", "page": "2"}, headers=MORE)
    assert "<tr" in more.content.decode() and "<li" not in more.content.decode()


def test_grouped_view_continues_the_open_group(big) -> None:  # type: ignore[no-untyped-def]
    """Newest decade first: 70 movies from the 2000s, then 60 from the 1990s. Page 2 holds
    the last 1990s movies, which belong to a group already on the page."""
    first = Client().get(big.get_absolute_url(), {"view": "grouped"}).content.decode()
    assert len(_item_ids(first)) == 100
    assert 'id="group-items-decade-1990"' in first
    more = Client().get(big.get_absolute_url(), {"view": "grouped", "page": "2"}, headers=MORE)
    html = more.content.decode()
    assert len(_item_ids(html)) == 30
    assert 'hx-swap-oob="beforeend:#group-items-decade-1990"' in html
    assert 'id="group-heading-decade-1990"' not in html  # no second heading


def test_filter_count_uses_all_matches(big) -> None:  # type: ignore[no-untyped-def]
    html = Client().get(big.get_absolute_url(), {"q": "Movie"}).content.decode()
    assert "Clear (130/130)" in html
    assert len(_item_ids(html)) == 100


def test_watch_progress_counts_every_movie(big, make_user) -> None:  # type: ignore[no-untyped-def]
    viewer = make_user("viewer@example.com")
    WatchSession.objects.create(user=viewer, list=big, name="Run")
    c = Client()
    c.force_login(viewer)
    html = c.get(big.get_absolute_url()).content.decode()
    assert len(_item_ids(html)) == 100
    assert 'max="130"' in html and "0 / 130 watched" in html


def test_list_page_and_more_query_items_only_once(big) -> None:  # type: ignore[no-untyped-def]
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    c = Client()
    c.get(big.get_absolute_url())  # warm site_settings cache
    with CaptureQueriesContext(connection) as full_ctx:
        c.get(big.get_absolute_url())
    full_item_queries = [q for q in full_ctx.captured_queries if '"lists_listitem"' in q["sql"]]
    assert len(full_item_queries) == 1

    with CaptureQueriesContext(connection) as more_ctx:
        c.get(big.get_absolute_url(), {"page": "2"}, headers=MORE)
    more_item_queries = [q for q in more_ctx.captured_queries if '"lists_listitem"' in q["sql"]]
    assert len(more_item_queries) == 1
