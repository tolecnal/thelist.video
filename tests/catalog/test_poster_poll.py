"""A pending poster's placeholder asks again until the poster is ready (or gives up)."""

import pytest
from django.template import Context, Template

from thelist.catalog.models import Poster

pytestmark = pytest.mark.django_db


def _tag(poster) -> str:  # type: ignore[no-untyped-def]
    t = Template("{% load posters %}{% poster_picture p width=64 alt='X' %}")
    return t.render(Context({"p": poster}))


def test_pending_poster_placeholder_polls(make_movie) -> None:  # type: ignore[no-untyped-def]
    p = make_movie(1).default_poster
    html = _tag(p)
    assert f'hx-get="/movies/posters/{p.pk}/?w=64&amp;alt=X&amp;n=1"' in html
    assert 'hx-trigger="load delay:3s"' in html


def test_ready_poster_fragment(client, make_movie) -> None:  # type: ignore[no-untyped-def]
    p = make_movie(2, poster_ready=True).default_poster
    html = client.get(f"/movies/posters/{p.pk}/?w=64&n=1").content.decode()
    assert "<picture>" in html
    assert "hx-get" not in html


def test_failed_poster_stops_polling(client, make_movie) -> None:  # type: ignore[no-untyped-def]
    p = make_movie(3).default_poster
    p.status = Poster.Status.FAILED
    p.save()
    r = client.get(f"/movies/posters/{p.pk}/?w=64&n=1")
    assert r.status_code == 200
    assert "<svg" in r.content.decode()
    assert "hx-get" not in r.content.decode()


def test_poll_limit(client, make_movie) -> None:  # type: ignore[no-untyped-def]
    p = make_movie(4).default_poster
    assert "hx-get" in client.get(f"/movies/posters/{p.pk}/?w=64&n=19").content.decode()
    assert "hx-get" not in client.get(f"/movies/posters/{p.pk}/?w=64&n=20").content.decode()


def test_poster_fragment_unknown_404(client) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/movies/posters/999999/").status_code == 404


def test_poster_fragment_hides_adult_movie(client, make_movie) -> None:  # type: ignore[no-untyped-def]
    movie = make_movie(7, poster_ready=True)
    poster = movie.default_poster
    movie.is_adult = True
    movie.save(update_fields=["is_adult"])
    assert client.get(f"/movies/posters/{poster.pk}/?w=64&n=1").status_code == 404


def test_list_item_pending_poster_polls(client, make_user, make_movie, make_list) -> None:  # type: ignore[no-untyped-def]
    owner = make_user("owner@example.com")
    lst = make_list(owner, movies=[make_movie(5)])
    client.force_login(owner)
    html = client.get(lst.get_absolute_url() + "edit/").content.decode()
    assert "/movies/posters/" in html


def test_rate_limited_poll_is_silent(client, make_movie) -> None:  # type: ignore[no-untyped-def]
    """Polls nobody asked for must never put a rate-limit banner on the page."""
    from django.core.cache import cache

    from thelist.core.models import SiteSetting

    cache.clear()
    SiteSetting.objects.update_or_create(key="ratelimit.poll", defaults={"value": "1/m"})
    p = make_movie(6).default_poster
    url = f"/movies/posters/{p.pk}/?w=64&n=1"
    client.get(url, headers={"HX-Request": "true"})
    r = client.get(url, headers={"HX-Request": "true"})
    assert r.status_code == 204
    assert "HX-Retarget" not in r.headers
    assert r.content == b""
