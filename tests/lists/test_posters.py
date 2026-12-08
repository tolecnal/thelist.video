from pathlib import Path

import pytest
from django.test import Client

from thelist.catalog.models import Poster
from thelist.lists import item_views

pytestmark = pytest.mark.django_db
HX = {"HX-Request": "true"}


def _ready(poster: Poster, tag: str) -> Poster:
    poster.status = Poster.Status.READY
    poster.files = {
        f: {w: f"posters/x/{tag}-{w}.{f}" for w in ("185", "342", "500")}
        for f in ("avif", "webp", "jpg")
    }
    poster.save()
    return poster


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def oc(owner) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(owner)
    return c


@pytest.fixture
def setup(owner, make_list, make_movie):  # type: ignore[no-untyped-def]
    movie = make_movie(1, "Alien", poster_ready=True)
    alt = _ready(movie.posters.create(file_path="/alt.jpg", vote_average=9), "alt")
    pending = movie.posters.create(file_path="/pending.jpg", vote_average=1)
    lst = make_list(owner, movies=[movie])
    item = lst.items.get()
    url = f"/lists/{lst.short_id}/items/{item.pk}/posters/"
    return {"movie": movie, "alt": alt, "pending": pending, "lst": lst, "item": item, "url": url}


def _jobs(app) -> list[int]:  # type: ignore[no-untyped-def]
    return sorted(
        j["args"]["poster_id"]
        for j in app.connector.jobs.values()
        if j["task_name"] == "catalog.download_poster"
    )


def test_picker_enqueues_pending_downloads(
    oc, setup, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        assert oc.get(setup["url"], headers=HX).status_code == 200
    assert _jobs(procrastinate_app) == [setup["pending"].pk]
    with django_capture_on_commit_callbacks(execute=True):
        oc.get(setup["url"] + "?poll=1", headers=HX)
    assert _jobs(procrastinate_app) == [setup["pending"].pk]  # polling doesn't re-queue


def test_picker_lists_ready_and_pending(oc, setup) -> None:
    html = oc.get(setup["url"], headers=HX).content.decode()
    assert f'name="poster" value="{setup["alt"].pk}"' in html
    assert f'name="poster" value="{setup["movie"].default_poster_id}"' in html
    assert f'value="{setup["pending"].pk}"' not in html
    assert 'data-pending="1"' in html
    # Highest-rated first.
    assert html.index(f'value="{setup["alt"].pk}"') < html.index(
        f'value="{setup["movie"].default_poster_id}"'
    )
    assert 'value="default"' in html


def test_picker_polls_while_pending_and_stops_when_ready(oc, setup) -> None:
    assert 'hx-trigger="every 3s"' in oc.get(setup["url"], headers=HX).content.decode()
    _ready(setup["pending"], "p")
    assert 'hx-trigger="every 3s"' not in oc.get(setup["url"], headers=HX).content.decode()


def test_picker_skips_removed_and_failed_and_caps(oc, setup) -> None:
    movie = setup["movie"]
    removed = _ready(movie.posters.create(file_path="/gone.jpg", tmdb_removed=True), "gone")
    failed = movie.posters.create(file_path="/bad.jpg", status=Poster.Status.FAILED)
    html = oc.get(setup["url"], headers=HX).content.decode()
    assert f'value="{removed.pk}"' not in html and f'value="{failed.pk}"' not in html
    Poster.objects.bulk_create(
        Poster(movie=movie, file_path=f"/many{i}.jpg", status=Poster.Status.PENDING)
        for i in range(80)
    )
    html = oc.get(setup["url"], headers=HX).content.decode()
    assert html.count("data-poster-option") <= 60


def test_choose_poster_sets_item_poster(oc, setup) -> None:
    r = oc.post(setup["url"], {"poster": setup["alt"].pk}, headers=HX)
    assert r.status_code == 200
    assert "posters/x/alt-" in r.content.decode()
    setup["item"].refresh_from_db()
    assert setup["item"].poster == setup["alt"]


def test_choose_default_clears(oc, setup) -> None:
    item = setup["item"]
    item.poster = setup["alt"]
    item.save()
    assert oc.post(setup["url"], {"poster": "default"}, headers=HX).status_code == 200
    item.refresh_from_db()
    assert item.poster is None


@pytest.mark.parametrize("value", ["other_movie", "pending", "junk"])
def test_choose_poster_of_other_movie_400(oc, setup, make_movie, value) -> None:
    poster = {
        "other_movie": lambda: make_movie(2, poster_ready=True).default_poster.pk,
        "pending": lambda: setup["pending"].pk,
        "junk": lambda: "abc",
    }[value]()
    assert oc.post(setup["url"], {"poster": poster}, headers=HX).status_code == 400
    setup["item"].refresh_from_db()
    assert setup["item"].poster is None


def test_chosen_poster_kept_when_tmdb_removed(oc, setup) -> None:
    item, alt = setup["item"], setup["alt"]
    oc.post(setup["url"], {"poster": alt.pk}, headers=HX)
    alt.tmdb_removed = True
    alt.save()
    html = oc.get(setup["url"], headers=HX).content.decode()
    assert f'value="{alt.pk}"' in html
    item.refresh_from_db()
    assert item.poster == alt
    assert "posters/x/alt-" in Client().get(setup["lst"].get_absolute_url()).content.decode()


def test_picker_404_for_other_users(make_user, setup) -> None:
    c = Client()
    c.force_login(make_user("x@example.com"))
    assert c.get(setup["url"], headers=HX).status_code == 404
    assert c.post(setup["url"], {"poster": setup["alt"].pk}, headers=HX).status_code == 404
    setup["item"].refresh_from_db()
    assert setup["item"].poster is None


def test_detail_uses_chosen_poster(oc, setup) -> None:
    lst = setup["lst"]
    html = Client().get(lst.get_absolute_url()).content.decode()
    assert "posters/x/alt-" not in html
    oc.post(setup["url"], {"poster": setup["alt"].pk}, headers=HX)
    assert "posters/x/alt-" in Client().get(lst.get_absolute_url()).content.decode()


def test_choose_in_first_four_queues_og(oc, setup, monkeypatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(item_views, "queue_og", lambda lst: calls.append(lst.pk))
    oc.post(setup["url"], {"poster": setup["alt"].pk}, headers=HX)
    assert calls == [setup["lst"].pk]


def test_picker_poll_is_rate_limited_silently(oc, setup) -> None:
    from django.core.cache import cache

    from thelist.core.models import SiteSetting

    cache.clear()
    SiteSetting.objects.update_or_create(key="ratelimit.poll", defaults={"value": "1/m"})
    assert oc.get(setup["url"] + "?poll=1", headers=HX).status_code == 200
    r = oc.get(setup["url"] + "?poll=1", headers=HX)
    assert r.status_code == 204 and r.content == b""


def test_edit_page_has_picker_button(oc, setup) -> None:
    html = oc.get(setup["lst"].get_absolute_url() + "edit/").content.decode()
    assert setup["url"] in html and 'x-data="posterPicker"' in html


def test_polling_does_not_use_write_budget(oc, setup) -> None:
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key="ratelimit.write", defaults={"value": "1/m"})
    for _ in range(5):
        assert oc.get(setup["url"] + "?poll=1", headers=HX).status_code == 200
    assert oc.post(setup["url"], {"poster": setup["alt"].pk}, headers=HX).status_code == 200


def test_choose_poster_rejects_superscript_digits(oc, setup) -> None:
    assert oc.post(setup["url"], {"poster": "²"}, headers=HX).status_code == 400


def test_choose_poster_returns_focus_marker(oc, setup) -> None:
    item = setup["item"]
    html = oc.post(setup["url"], {"poster": setup["alt"].pk}, headers=HX).content.decode()
    assert f'id="poster-open-{item.pk}"' in html
    assert "data-focus-opener" in html
    # A plain render (the edit page) does not grab focus.
    edit = oc.get(setup["lst"].get_absolute_url() + "edit/").content.decode()
    assert f'id="poster-open-{item.pk}"' in edit and "data-focus-opener" not in edit


def test_picker_script_restores_focus_and_stops_polling() -> None:
    js = (Path(__file__).parents[2] / "src/thelist/static/js/lists.js").read_text()
    picker = js.split('Alpine.data("posterPicker"', 1)[1]
    assert "focusOpener" in picker and ".focus()" in picker
    assert 'addEventListener("close"' in picker  # Esc closes the dialog too
    assert "replaceChildren()" in picker  # emptying the grid stops its polling
