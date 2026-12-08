import hashlib
import re
from pathlib import Path

import pytest
from django.test import Client

from thelist.core.models import SiteSetting
from thelist.lists import item_views
from thelist.lists.models import MovieList

pytestmark = pytest.mark.django_db
HX = {"HX-Request": "true"}
SORTABLE = Path(__file__).parents[2] / "src/thelist/static/vendor/sortable.min.js"
SORTABLE_SHA256 = "bf4241bc73fef7f11c59a283a69fe8051cdd31c6d8ff5a2b9ba219e7831fcf76"


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def oc(owner) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(owner)
    return c


@pytest.fixture
def lst(owner, make_list, make_movie) -> MovieList:  # type: ignore[no-untyped-def]
    return make_list(owner, movies=[make_movie(i) for i in (1, 2, 3, 4, 5)])


def _ids(lst: MovieList) -> list[int]:
    return list(lst.items.values_list("pk", flat=True))


def _tmdb(lst: MovieList) -> list[int]:
    return list(lst.items.values_list("movie__tmdb_id", flat=True))


def _order(c: Client, lst: MovieList, ids: list[object]):  # type: ignore[no-untyped-def]
    return c.post(f"/lists/{lst.short_id}/items/order/", {"item": ids}, headers=HX)


def test_reorder_sets_positions(oc, lst) -> None:
    ids = _ids(lst)
    r = _order(oc, lst, list(reversed(ids)))
    assert r.status_code == 200 and 'id="list-items"' in r.content.decode()
    assert _tmdb(lst) == [5, 4, 3, 2, 1]
    assert list(lst.items.values_list("position", flat=True)) == [0, 1, 2, 3, 4]


def test_reorder_rejects_foreign_ids(oc, owner, lst, make_list, make_movie) -> None:
    other = make_list(owner, "Other", movies=[make_movie(99)])
    ids = _ids(lst)
    ids[0] = other.items.get().pk
    assert _order(oc, lst, ids).status_code == 400
    assert _tmdb(lst) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("mangle", ["missing", "duplicate", "extra_unknown", "empty"])
def test_reorder_rejects_missing_or_duplicate_ids(oc, lst, mangle) -> None:
    ids = _ids(lst)
    bad = {
        "missing": ids[:-1],
        "duplicate": [*ids[:-1], ids[0]],
        "extra_unknown": [*ids, 999_999],
        "empty": [],
    }[mangle]
    assert _order(oc, lst, bad).status_code == 400
    assert _tmdb(lst) == [1, 2, 3, 4, 5]


def test_reorder_rejects_non_numeric(oc, lst) -> None:
    ids: list[object] = _ids(lst)
    ids[2] = "abc"
    assert _order(oc, lst, ids).status_code == 400
    assert _order(oc, lst, [*_ids(lst)[:-1], "-1"]).status_code == 400
    assert _tmdb(lst) == [1, 2, 3, 4, 5]


def test_reorder_other_users_list_404(make_user, lst) -> None:
    c = Client()
    c.force_login(make_user("x@example.com"))
    assert _order(c, lst, list(reversed(_ids(lst)))).status_code == 404
    assert _tmdb(lst) == [1, 2, 3, 4, 5]


def test_move_up_down_and_ends(oc, lst) -> None:
    def move(tmdb_id: int, direction: str) -> int:
        item = lst.items.get(movie__tmdb_id=tmdb_id)
        url = f"/lists/{lst.short_id}/items/{item.pk}/move/"
        return oc.post(url, {"direction": direction}, headers=HX).status_code

    assert move(3, "up") == 200
    assert _tmdb(lst) == [1, 3, 2, 4, 5]
    assert move(1, "down") == 200
    assert _tmdb(lst) == [3, 1, 2, 4, 5]
    assert move(3, "up") == 200  # already first: no change
    assert move(5, "down") == 200  # already last: no change
    assert _tmdb(lst) == [3, 1, 2, 4, 5]
    assert move(2, "sideways") == 400
    assert list(lst.items.values_list("position", flat=True)) == [0, 1, 2, 3, 4]


def test_move_other_users_404(make_user, lst) -> None:
    c = Client()
    c.force_login(make_user("x@example.com"))
    item = lst.items.first()
    url = f"/lists/{lst.short_id}/items/{item.pk}/move/"
    assert c.post(url, {"direction": "down"}, headers=HX).status_code == 404


def test_reorder_queues_og(oc, lst, monkeypatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(item_views, "queue_og", lambda lst: calls.append(lst.pk))
    _order(oc, lst, list(reversed(_ids(lst))))
    item = lst.items.last()
    oc.post(f"/lists/{lst.short_id}/items/{item.pk}/move/", {"direction": "up"}, headers=HX)
    assert calls == [lst.pk, lst.pk]


def test_reorder_rate_limited(oc, lst) -> None:
    SiteSetting.objects.update_or_create(key="ratelimit.write", defaults={"value": "1/m"})
    assert _order(oc, lst, _ids(lst)).status_code == 200
    assert _order(oc, lst, _ids(lst)).status_code == 429


def test_sortable_vendored_with_checksum() -> None:
    assert hashlib.sha256(SORTABLE.read_bytes()).hexdigest() == SORTABLE_SHA256
    assert SORTABLE.read_text().startswith("/*! Sortable 1.15.7 - MIT")


def test_edit_page_loads_sortable_with_nonce(oc, lst) -> None:
    r = oc.get(lst.get_absolute_url() + "edit/")
    html = r.content.decode()
    nonce = r.context["csp_nonce"]
    assert re.search(rf'<script src="[^"]*sortable\.min[^"]*" nonce="{nonce}"', html)
    assert 'x-data="sortableList"' in html and 'class="drag-handle' in html
    assert '<meta name="csrf-token"' in html
    assert html.count('aria-label="Move') == 2 * 5
    public = Client().get(lst.get_absolute_url()).content.decode()
    assert "sortable.min" not in public and "drag-handle" not in public


def test_reorder_works_with_hidden_adult_item(oc, lst) -> None:
    hidden = lst.items.get(movie__tmdb_id=3)
    hidden.movie.is_adult = True
    hidden.movie.save()
    visible = [i for i in _ids(lst) if i != hidden.pk]
    assert _order(oc, lst, list(reversed(visible))).status_code == 200
    assert _tmdb(lst) == [5, 4, 2, 1, 3]  # the hidden item goes last


def test_move_buttons_have_stable_ids_for_focus(oc, lst) -> None:
    item = lst.items.first()
    html = oc.post(
        f"/lists/{lst.short_id}/items/{item.pk}/move/", {"direction": "down"}, headers=HX
    ).content.decode()
    assert f'id="move-up-{item.pk}"' in html and f'id="move-down-{item.pk}"' in html


def test_rate_limited_htmx_write_goes_to_flash_not_items(oc, lst) -> None:
    SiteSetting.objects.update_or_create(key="ratelimit.write", defaults={"value": "1/m"})
    item = lst.items.first()
    url = f"/lists/{lst.short_id}/items/{item.pk}/move/"
    oc.post(url, {"direction": "down"}, headers=HX)
    r = oc.post(url, {"direction": "down"}, headers=HX)
    assert r.status_code == 429
    assert r["HX-Retarget"] == "#flash" and r["HX-Reswap"] == "innerHTML"
    assert 'id="flash"' in oc.get(lst.get_absolute_url() + "edit/").content.decode()


def test_order_rejects_superscript_digits(oc, lst) -> None:
    url = f"/lists/{lst.short_id}/items/order/"
    assert oc.post(url, {"item": ["²", *map(str, _ids(lst)[1:])]}, headers=HX).status_code == 400


def test_move_skips_hidden_adult_item(oc, lst) -> None:
    items = list(lst.items.select_related("movie"))
    # Hide item at index 1; moving item 0 down must swap with visible item 2, not hidden item 1.
    items[1].movie.is_adult = True
    items[1].movie.save(update_fields=["is_adult"])
    r = oc.post(
        f"/lists/{lst.short_id}/items/{items[0].pk}/move/", {"direction": "down"}, headers=HX
    )
    assert r.status_code == 200
    visible_tmdbs = list(
        lst.items.filter(movie__is_adult=False).values_list("movie__tmdb_id", flat=True)
    )
    assert visible_tmdbs[:2] == [3, 1]
