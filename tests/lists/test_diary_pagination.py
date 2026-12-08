"""The diary pages its entries; its stats still cover the whole year (or all time)."""

from datetime import date, timedelta

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from thelist.catalog.models import Movie
from thelist.lists.models import WatchedItem, WatchSession

pytestmark = pytest.mark.django_db
URL = reverse("lists:diary")


@pytest.fixture
def me(make_user):  # type: ignore[no-untyped-def]
    return make_user("diarist@example.com")


@pytest.fixture
def client_for(me):  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(me)
    return c


def _entries(user, make_list, dated: int, undated: int = 0, *, start=date(2026, 12, 1)):  # type: ignore[no-untyped-def]
    base = Movie.objects.count()
    movies = Movie.objects.bulk_create(
        [
            Movie(tmdb_id=50000 + base + i, title=f"Film {base + i:03d}", slug="f", runtime=100)
            for i in range(dated + undated)
        ]
    )
    lst = make_list(user, "Watch", movies=movies)
    session = WatchSession.objects.create(user=user, list=lst, name="Run")
    WatchedItem.objects.bulk_create(
        [
            WatchedItem(
                session=session,
                movie=m,
                watched_on=start - timedelta(days=i) if i < dated else None,
            )
            for i, m in enumerate(movies)
        ]
    )
    return movies


def test_diary_paginates_50(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    movies = _entries(me, make_list, 120, start=date(2026, 12, 31))
    page1 = client_for.get(URL).content.decode()
    assert movies[0].title in page1 and movies[49].title in page1
    assert movies[50].title not in page1
    page3 = client_for.get(URL + "?page=3").content.decode()
    assert movies[119].title in page3 and movies[99].title not in page3
    page2 = client_for.get(URL + "?year=2026&page=2").content.decode()
    assert movies[50].title in page2
    assert "?year=2026&page=3" in page2 and "?year=2026&page=1" in page2


def test_diary_stats_cover_whole_year_not_page(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    _entries(me, make_list, 120, start=date(2026, 12, 31))
    resp = client_for.get(URL + "?year=2026&page=2")
    assert resp.context["total_watches"] == 120
    assert resp.context["unique_movie_count"] == 120
    assert resp.context["total_runtime_label"] == "200h"
    assert resp.context["years"] == [2026]


def test_diary_undated_only_on_last_page(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    _entries(me, make_list, 60, 3)
    heading = "Checked off without a watch date"
    assert heading not in client_for.get(URL).content.decode()
    assert heading in client_for.get(URL + "?page=2").content.decode()


def test_diary_only_undated(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    movies = _entries(me, make_list, 0, 2)
    resp = client_for.get(URL)
    html = resp.content.decode()
    assert movies[0].title in html and movies[1].title in html
    assert resp.context["total_watches"] == 2


def test_diary_bad_page_param(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    _entries(me, make_list, 3)
    for page in ("abc", "999", "-1"):
        assert client_for.get(URL + f"?page={page}").status_code == 200


def _query_count(client, me, make_list, n: int) -> int:  # type: ignore[no-untyped-def]
    WatchedItem.objects.all().delete()
    _entries(me, make_list, n)
    client.get(URL)  # warm per-process caches
    with CaptureQueriesContext(connection) as ctx:
        client.get(URL)
    return sum(
        1
        for q in ctx.captured_queries
        if "django_session" not in q["sql"] and "core_sitesetting" not in q["sql"]
    )


def test_diary_query_count_bounded(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    # Both fit one (last) page, so both also query undated entries: per-entry N+1 shows.
    assert _query_count(client_for, me, make_list, 5) == _query_count(client_for, me, make_list, 45)


def test_diary_stays_private(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    _entries(me, make_list, 2)
    resp = client_for.get(URL)
    assert "no-store" in resp["Cache-Control"]


def test_diary_bounds_undated_entries(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    """Checklists without dates are the default: undated entries must page too."""
    _entries(me, make_list, 0, 120)
    resp = client_for.get(URL)
    shown = len(resp.context["dated_entries"]) + len(resp.context["undated_entries"])
    assert shown == 50
    assert resp.context["total_watches"] == 120
    last = client_for.get(URL + "?page=3")
    assert len(last.context["undated_entries"]) == 20


def test_diary_dated_before_undated_across_pages(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    _entries(me, make_list, 30, 40)
    first = client_for.get(URL)
    assert (len(first.context["dated_entries"]), len(first.context["undated_entries"])) == (30, 20)
    second = client_for.get(URL + "?page=2")
    assert (len(second.context["dated_entries"]), len(second.context["undated_entries"])) == (0, 20)
    assert "?page=1" in second.content.decode()


def test_diary_undated_only_renders_pagination_controls(client_for, me, make_list) -> None:  # type: ignore[no-untyped-def]
    _entries(me, make_list, 0, 60)
    page1 = client_for.get(URL).content.decode()
    assert 'aria-label="Diary pages"' in page1
    assert "?page=2" in page1
