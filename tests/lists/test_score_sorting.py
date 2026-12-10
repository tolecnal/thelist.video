"""Sorting lists by MDBList scores, and the score columns in table and standard views."""

from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from thelist.catalog.models import MovieScores
from thelist.lists import access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _key(settings) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = "k-test"


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


def _score(movie: Any, **fields: Any) -> None:
    MovieScores.objects.create(movie=movie, **fields)


def _order(html: str, titles: list[str]) -> list[str]:
    return sorted(titles, key=html.index)


def test_score_sort_puts_unscored_last(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    a, b, c = make_movie(1, "Aaa"), make_movie(2, "Bbb"), make_movie(3, "Ccc")
    _score(a, rt_critic=None)
    _score(b, rt_critic=90)
    _score(c, rt_critic=60)
    lst = make_list(owner, "Scored", movies=[b, a, c])
    assert [i.movie.title for i in access.visible_items(lst, "rt_critic_desc")] == [
        "Bbb",
        "Ccc",
        "Aaa",
    ]
    d = make_movie(4, "Ddd")  # no scores row at all, last in custom order
    lst2 = make_list(owner, "Mixed", movies=[d, a, c])
    assert [i.movie.title for i in access.visible_items(lst2, "rt_critic_desc")] == [
        "Ccc",
        "Ddd",
        "Aaa",
    ]


@pytest.mark.parametrize(
    ("sort", "field"),
    [
        ("rt_audience_desc", "rt_audience"),
        ("imdb_desc", "imdb_rating"),
        ("metacritic_desc", "metacritic"),
    ],
)
def test_each_score_sort(owner, make_list, make_movie, sort, field) -> None:  # type: ignore[no-untyped-def]
    low, high = make_movie(1, "Low"), make_movie(2, "High")
    _score(low, **{field: 5})
    _score(high, **{field: 9})
    lst = make_list(owner, "S", movies=[low, high])
    assert [i.movie.title for i in access.visible_items(lst, sort)] == ["High", "Low"]


def test_score_sorts_hidden_without_key(owner, make_list, make_movie, settings) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, "Opts", movies=[make_movie(1, "One")])
    assert 'value="rt_critic_desc"' in Client().get(lst.get_absolute_url()).content.decode()
    settings.MDBLIST_API_KEY = ""
    html = Client().get(lst.get_absolute_url()).content.decode()
    for key in ("rt_critic_desc", "rt_audience_desc", "imdb_desc", "metacritic_desc"):
        assert f'value="{key}"' not in html


def test_score_sort_param_ignored_without_key(owner, make_list, make_movie, settings) -> None:  # type: ignore[no-untyped-def]
    settings.MDBLIST_API_KEY = ""
    a, b = make_movie(1, "First"), make_movie(2, "Second")
    _score(a, imdb_rating=1)
    _score(b, imdb_rating=9)
    lst = make_list(owner, "Custom", movies=[a, b])
    assert access.clean_sort("imdb_desc") == "custom"
    html = Client().get(lst.get_absolute_url() + "?sort=imdb_desc").content.decode()
    assert _order(html, ["First", "Second"]) == ["First", "Second"]


@pytest.mark.parametrize("view", ["table", "standard", ""])
def test_table_and_standard_show_rt_and_imdb(owner, make_list, make_movie, settings, view) -> None:  # type: ignore[no-untyped-def]
    m = make_movie(1, "Scored")
    _score(m, rt_critic=83, imdb_rating="8.7")
    lst = make_list(owner, "V", movies=[m])
    qs = f"?view={view}" if view else ""
    html = Client().get(lst.get_absolute_url() + qs).content.decode()
    assert "83%" in html and "8.7" in html
    settings.MDBLIST_API_KEY = ""
    html = Client().get(lst.get_absolute_url() + qs).content.decode()
    assert "83%" not in html


def _item_queries(owner, make_list, make_movie, n: int, view: str = "table") -> int:  # type: ignore[no-untyped-def]
    movies = [make_movie(100 * n + i, f"Q{n}-{i}") for i in range(n)]
    for m in movies:
        _score(m, rt_critic=50, imdb_rating=5)
    lst = make_list(owner, f"Q{n}", movies=movies)
    client = Client()
    qs = f"?view={view}" if view else ""
    client.get(lst.get_absolute_url() + qs)  # warm caches
    with CaptureQueriesContext(connection) as ctx:
        client.get(lst.get_absolute_url() + qs)
    return sum(1 for q in ctx.captured_queries if "catalog_moviescores" in q["sql"])


@pytest.mark.parametrize("view", ["table", ""])
def test_list_query_count_unchanged(owner, make_list, make_movie, view) -> None:  # type: ignore[no-untyped-def]
    assert _item_queries(owner, make_list, make_movie, 1, view) == _item_queries(
        owner, make_list, make_movie, 5, view
    )
