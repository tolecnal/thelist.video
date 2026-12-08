"""'Where to watch' on movie pages: the visitor's country, logos, JustWatch credit."""

from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from thelist.catalog import tmdb
from thelist.catalog.models import WatchProvider

pytestmark = pytest.mark.django_db
LINK = "https://www.themoviedb.org/movie/603-the-matrix/watch?locale=NO"


def _offers(region: str = "NO", **kinds: list[int]) -> dict[str, Any]:
    return {
        "link": LINK.replace("NO", region),
        **{k: kinds.get(k, []) for k in ("flatrate", "free", "ads", "rent", "buy")},
    }


@pytest.fixture
def providers() -> None:
    WatchProvider.objects.create(
        provider_id=8,
        name="Netflix",
        logo_path="/n.png",
        logo="providers/8-abcd1234.png",
        status=WatchProvider.Status.READY,
    )
    WatchProvider.objects.create(provider_id=2, name="Apple TV Store", logo_path="/a.png")
    WatchProvider.objects.create(
        provider_id=76,
        name="Viaplay",
        logo_path="/v.png",
        logo="providers/76-ffff0000.png",
        status=WatchProvider.Status.READY,
    )


@pytest.fixture
def matrix(make_movie, providers):  # type: ignore[no-untyped-def]
    return make_movie(
        603,
        "The Matrix",
        watch_providers={
            "NO": _offers(flatrate=[8], rent=[2]),
            "SE": _offers("SE", flatrate=[76]),
        },
    )


def _html(client: Client, movie) -> str:  # type: ignore[no-untyped-def]
    response = client.get(movie.get_absolute_url())
    assert response.status_code == 200
    return response.content.decode()


def _signed_in(make_user, region: str = "") -> Client:  # type: ignore[no-untyped-def]
    user = make_user("watcher@example.com")
    user.watch_region = region
    user.save()
    client = Client()
    client.force_login(user)
    return client


def test_block_shows_groups_in_order(matrix) -> None:  # type: ignore[no-untyped-def]
    html = _html(Client(), matrix)
    assert "Where to watch in Norway" in html
    assert '<img src="/media/providers/8-abcd1234.png"' in html and 'alt="Netflix"' in html
    assert html.index("Stream") < html.index("Rent")
    assert "Streaming data from JustWatch" in html
    assert 'href="https://www.themoviedb.org/movie/603/watch?locale=NO"' in html
    assert 'rel="noopener noreferrer"' in html


def test_pending_logo_renders_text_chip(matrix) -> None:  # type: ignore[no-untyped-def]
    html = _html(Client(), matrix)
    assert "Apple TV Store" in html
    assert 'alt="Apple TV Store"' not in html


def test_user_region_used(matrix, make_user) -> None:  # type: ignore[no-untyped-def]
    html = _html(_signed_in(make_user, "SE"), matrix)
    assert "Where to watch in Sweden" in html and 'alt="Viaplay"' in html
    assert 'alt="Netflix"' not in html


def test_unknown_user_region_falls_back(matrix, make_user) -> None:  # type: ignore[no-untyped-def]
    html = _html(_signed_in(make_user, "QQ"), matrix)
    assert "Where to watch in Norway" in html


def test_empty_region_message(make_movie, make_user, providers) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(604, "Elsewhere", watch_providers={"SE": _offers("SE", flatrate=[76])})
    anonymous = _html(Client(), movie)
    assert "No streaming options known in Norway." in anonymous
    assert f'href="{reverse("accounts:settings")}"' not in anonymous
    signed_in = _html(_signed_in(make_user), movie)
    assert f'href="{reverse("accounts:settings")}"' in signed_in


def test_movie_without_provider_data(make_movie) -> None:  # type: ignore[no-untyped-def]
    html = _html(Client(), make_movie(605, "Unknown", watch_providers=None))
    assert "Where to watch" not in html and "JustWatch" not in html


def test_no_tmdb_call_on_page_view(matrix, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def boom(**kwargs: Any) -> None:
        raise AssertionError("no TMDB call on a page view")

    monkeypatch.setattr(tmdb, "get_client", boom)
    assert "Netflix" in _html(Client(), matrix)


def test_anonymous_page_sets_no_cookie(matrix) -> None:  # type: ignore[no-untyped-def]
    response = Client().get(matrix.get_absolute_url())
    assert not response.cookies


def _provider_queries(make_movie, n: int) -> int:  # type: ignore[no-untyped-def]
    ids = list(range(1000 * n, 1000 * n + n))
    WatchProvider.objects.bulk_create([WatchProvider(provider_id=i, name=f"P{i}") for i in ids])
    movie = make_movie(700 + n, f"Many {n}", watch_providers={"NO": _offers(flatrate=ids)})
    client = Client()
    client.get(movie.get_absolute_url())
    with CaptureQueriesContext(connection) as ctx:
        client.get(movie.get_absolute_url())
    return sum(1 for q in ctx.captured_queries if "catalog_watchprovider" in q["sql"])


def test_provider_query_count(make_movie) -> None:  # type: ignore[no-untyped-def]
    assert _provider_queries(make_movie, 1) == _provider_queries(make_movie, 10) == 1


def test_watch_link_built_from_tmdb_id_not_stored(make_movie, providers) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(
        606,
        "Linked",
        watch_providers={"NO": {**_offers(flatrate=[8]), "link": "https://evil.example/x"}},
    )
    html = _html(Client(), movie)
    assert 'href="https://www.themoviedb.org/movie/606/watch?locale=NO"' in html
    assert "evil.example" not in html


def test_apply_details_does_not_store_link() -> None:
    from thelist.catalog.importer import apply_details
    from thelist.catalog.models import Movie

    from .conftest import movie_payload

    movie = Movie(tmdb_id=603)
    payload = movie_payload(
        **{"watch/providers": {"results": {"NO": {"link": LINK, "flatrate": []}}}}
    )
    apply_details(movie, payload)
    movie.refresh_from_db()
    assert "link" not in movie.watch_providers["NO"]


def test_list_pages_do_not_load_watch_providers(make_movie, make_user, make_list) -> None:  # type: ignore[no-untyped-def]
    owner = make_user("lister@example.com")
    lst = make_list(owner, "Big", movies=[make_movie(607, "A", watch_providers={"NO": _offers()})])
    client = Client()
    client.get(lst.get_absolute_url())
    with CaptureQueriesContext(connection) as ctx:
        client.get(lst.get_absolute_url())
    item_sql = [q["sql"] for q in ctx.captured_queries if "lists_listitem" in q["sql"]]
    assert item_sql and all("watch_providers" not in sql for sql in item_sql)
