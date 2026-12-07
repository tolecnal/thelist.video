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


def test_list_item_pending_poster_polls(client, make_user, make_movie, make_list) -> None:  # type: ignore[no-untyped-def]
    owner = make_user("owner@example.com")
    lst = make_list(owner, movies=[make_movie(5)])
    client.force_login(owner)
    html = client.get(lst.get_absolute_url() + "edit/").content.decode()
    assert "/movies/posters/" in html
