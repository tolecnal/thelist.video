import pytest
from django.test import Client

from thelist.core.models import SiteSetting
from thelist.lists.models import MovieList

pytestmark = pytest.mark.django_db
V = MovieList.Visibility


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def other(make_user):  # type: ignore[no-untyped-def]
    return make_user("other@example.com")


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    if user is not None:
        c.force_login(user)
    return c


def test_public_detail_anyone(owner, make_list, make_movie) -> None:
    lst = make_list(owner, "Best Heists", movies=[make_movie(1, "Heat")], description="Crime")
    r = Client().get(lst.get_absolute_url())
    assert r.status_code == 200
    html = r.content.decode()
    assert "Best Heists" in html and "Heat" in html and "Crime" in html
    assert owner.public_name in html


@pytest.mark.parametrize("viewer", ["anon", "other"])
def test_private_detail_404_for_others_and_anonymous(owner, other, make_list, viewer) -> None:
    lst = make_list(owner, visibility=V.PRIVATE)
    r = _as(other if viewer == "other" else None).get(lst.get_absolute_url())
    assert r.status_code == 404
    assert _as(owner).get(lst.get_absolute_url()).status_code == 200


def test_unlisted_detail_by_short_id_404_for_others(owner, other, make_list) -> None:
    lst = make_list(owner, visibility=V.UNLISTED)
    assert Client().get(lst.get_absolute_url()).status_code == 404
    assert _as(other).get(lst.get_absolute_url()).status_code == 404


def test_unlisted_by_token_anyone_noindex(owner, make_list) -> None:
    lst = make_list(owner, "Shh", visibility=V.UNLISTED)
    r = Client().get(lst.share_url())
    assert r.status_code == 200
    assert "Shh" in r.content.decode()
    assert r["X-Robots-Tag"] == "noindex, nofollow"
    assert '<meta name="robots" content="noindex, nofollow">' in r.content.decode()
    assert "private" in r["Cache-Control"]


def test_private_by_token_404(owner, other, make_list) -> None:
    lst = make_list(owner, visibility=V.PRIVATE)
    assert Client().get(lst.share_url()).status_code == 404
    assert _as(other).get(lst.share_url()).status_code == 404


def test_public_by_token_redirects_to_canonical(owner, make_list) -> None:
    lst = make_list(owner, visibility=V.UNLISTED)
    token_url = lst.share_url()
    lst.visibility = V.PUBLIC
    lst.save()
    r = Client().get(token_url)
    assert r.status_code == 302  # temporary: the list may go back to unlisted
    assert r["Location"] == lst.get_absolute_url()


def test_regenerated_token_kills_old_link(owner, make_list) -> None:
    lst = make_list(owner, visibility=V.UNLISTED)
    old = lst.share_url()
    c = _as(owner)
    edit = lst.get_absolute_url() + "edit/"
    r = c.post(lst.get_absolute_url() + "token/")
    assert r.status_code == 302 and r["Location"] == edit
    lst.refresh_from_db()
    assert Client().get(old).status_code == 404
    assert Client().get(lst.share_url()).status_code == 200


def test_token_regenerate_owner_only(owner, other, make_list) -> None:
    lst = make_list(owner, visibility=V.UNLISTED)
    token = lst.share_token
    assert _as(other).post(lst.get_absolute_url() + "token/").status_code == 404
    lst.refresh_from_db()
    assert lst.share_token == token


def test_wrong_slug_redirects(owner, make_list) -> None:
    lst = make_list(owner, "Real Title")
    r = Client().get(f"/l/old-title-{lst.short_id}/")
    assert r.status_code == 302  # temporary: browsers must not remember it (see below)
    assert r["Location"] == lst.get_absolute_url()


def test_create_requires_login() -> None:
    r = Client().get("/lists/new/")
    assert r.status_code == 302 and "/accounts/login/" in r["Location"]


def test_create_list_redirects_to_edit(owner) -> None:
    r = _as(owner).post(
        "/lists/new/", {"title": "Rainy Days", "description": "", "visibility": "unlisted"}
    )
    lst = MovieList.objects.get(owner=owner)
    assert r.status_code == 302 and r["Location"] == lst.get_absolute_url() + "edit/"
    assert lst.title == "Rainy Days" and lst.visibility == V.UNLISTED


def test_create_defaults_to_private(owner) -> None:
    r = _as(owner).get("/lists/new/")
    assert r.context["form"]["visibility"].value() == V.PRIVATE


def test_list_limit_boundary(owner) -> None:
    MovieList.objects.bulk_create(
        MovieList(owner=owner, title=f"L{i}", slug=f"l{i}") for i in range(199)
    )
    c = _as(owner)
    data = {"title": "Two hundred", "description": "", "visibility": "private"}
    assert c.post("/lists/new/", data).status_code == 302
    r = c.post("/lists/new/", {**data, "title": "One too many"})
    assert r.status_code == 200
    assert "You can have at most 200 lists." in r.content.decode()
    assert MovieList.objects.filter(owner=owner).count() == 200


def test_list_limit_reads_site_setting(owner, make_list) -> None:
    SiteSetting.objects.update_or_create(key="lists.max_per_user", defaults={"value": 1})
    make_list(owner)
    r = _as(owner).post("/lists/new/", {"title": "X", "visibility": "private"})
    assert "You can have at most 1 lists." in r.content.decode()


def test_edit_and_delete_owner_only(owner, other, make_list) -> None:
    lst = make_list(owner, "Mine", visibility=V.PUBLIC)
    base = lst.get_absolute_url()
    c = _as(other)
    assert c.get(base + "edit/").status_code == 404
    assert c.post(base + "edit/", {"title": "Hacked", "visibility": "public"}).status_code == 404
    assert c.post(base + "delete/", {"confirm": "yes"}).status_code == 404
    assert Client().get(base + "edit/").status_code in (302, 404)
    lst.refresh_from_db()
    assert lst.title == "Mine"

    o = _as(owner)
    r = o.post(
        base + "edit/", {"title": "Mine Renamed", "description": "d", "visibility": "public"}
    )
    lst.refresh_from_db()
    assert lst.title == "Mine Renamed" and r.status_code == 302
    assert r["Location"] == lst.get_absolute_url() + "edit/"


def test_delete_requires_confirm(owner, make_list) -> None:
    lst = make_list(owner)
    c = _as(owner)
    r = c.post(lst.get_absolute_url() + "delete/", {})
    assert r.status_code == 400
    assert MovieList.objects.filter(pk=lst.pk).exists()
    r = c.post(lst.get_absolute_url() + "delete/", {"confirm": "yes"})
    assert r.status_code == 302 and r["Location"] == "/"
    assert not MovieList.objects.filter(pk=lst.pk).exists()


def test_owner_pages_not_cacheable(owner, make_list) -> None:
    c = _as(owner)
    for lst in (make_list(owner, visibility=V.PRIVATE), make_list(owner, visibility=V.UNLISTED)):
        for url in (lst.get_absolute_url(), lst.get_absolute_url() + "edit/"):
            r = c.get(url)
            assert r.status_code == 200
            assert "private" in r["Cache-Control"] and "no-store" in r["Cache-Control"]
            assert r["X-Robots-Tag"] == "noindex, nofollow"


def test_owner_sees_share_box_for_unlisted(owner, make_list) -> None:
    lst = make_list(owner, visibility=V.UNLISTED)
    html = _as(owner).get(lst.get_absolute_url()).content.decode()
    assert lst.share_url() in html and 'x-data="copyLink"' in html
    public = make_list(owner, visibility=V.PUBLIC)
    assert 'x-data="copyLink"' not in _as(owner).get(public.get_absolute_url()).content.decode()


def test_owner_email_never_rendered(owner, make_list) -> None:
    for vis in (V.PUBLIC, V.UNLISTED):
        lst = make_list(owner, visibility=vis)
        html = Client().get(lst.canonical_url()).content.decode()
        assert "owner@example.com" not in html


def test_adult_item_hidden_on_detail(owner, make_list, make_movie) -> None:
    lst = make_list(
        owner, movies=[make_movie(1, "Fine Film"), make_movie(2, "Adult Film", is_adult=True)]
    )
    html = Client().get(lst.get_absolute_url()).content.decode()
    assert "Fine Film" in html and "Adult Film" not in html


def test_title_required_and_capped(owner) -> None:
    c = _as(owner)
    assert c.post("/lists/new/", {"title": "", "visibility": "private"}).status_code == 200
    assert c.post("/lists/new/", {"title": "x" * 121, "visibility": "private"}).status_code == 200
    assert not MovieList.objects.exists()


def test_visibility_labels_lazy() -> None:
    from django.utils.functional import Promise

    from thelist.lists.models import MovieList

    for choice in MovieList.Visibility:
        assert isinstance(choice.label, Promise)


def test_status_message_swaps_inner_html(owner, make_list, make_movie) -> None:
    lst = make_list(owner, movies=[make_movie(1)])
    r = _as(owner).post(
        f"/lists/{lst.short_id}/items/", {"tmdb_id": 1}, headers={"HX-Request": "true"}
    )
    html = r.content.decode()
    # innerHTML keeps the role=status node in place, so screen readers announce the text.
    assert '<p id="list-message" hx-swap-oob="innerHTML">' in html


def test_form_get_does_not_use_write_budget(owner, make_list) -> None:
    from django.core.cache import cache

    cache.clear()
    SiteSetting.objects.update_or_create(key="ratelimit.write", defaults={"value": "1/m"})
    c = _as(owner)
    lst = make_list(owner, "Budget")
    assert c.get("/lists/new/").status_code == 200
    assert c.get("/lists/new/").status_code == 200
    assert c.get(lst.get_absolute_url() + "edit/").status_code == 200
    r = c.post("/lists/new/", {"title": "Fresh", "visibility": "private"})
    assert r.status_code == 302


def test_slug_redirect_is_temporary(owner, make_list) -> None:
    lst = make_list(owner, "First Name")
    first = lst.get_absolute_url()
    c = _as(owner)
    edit = lst.get_absolute_url() + "edit/"
    c.post(edit, {"title": "Second Name", "visibility": "public"})
    lst.refresh_from_db()
    second = lst.get_absolute_url()
    r = Client().get(first)
    assert (r.status_code, r["Location"]) == (302, second)
    c.post(second + "edit/", {"title": "First Name", "visibility": "public"})
    r = Client().get(second)
    assert (r.status_code, r["Location"]) == (302, first)  # renamed back: no loop
    assert Client().get(first).status_code == 200


def test_signed_in_home_is_private(owner) -> None:
    signed_in = _as(owner).get("/")
    assert "private" in signed_in.get("Cache-Control", "")
    assert "private" not in Client().get("/").get("Cache-Control", "")


def test_create_locks_owner_row(owner) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as ctx:
        r = _as(owner).post("/lists/new/", {"title": "Locked", "visibility": "private"})
    assert r.status_code == 302
    assert any(
        "FOR UPDATE" in q["sql"] and '"accounts_user"' in q["sql"] for q in ctx.captured_queries
    )


def test_private_round_trip_kills_old_token(owner, make_list) -> None:
    c = _as(owner)
    lst = make_list(owner, "Round Trip", visibility=V.UNLISTED)
    old = lst.share_url()
    edit = lst.get_absolute_url() + "edit/"
    c.post(edit, {"title": "Round Trip", "visibility": "private"})
    c.post(edit, {"title": "Round Trip", "visibility": "unlisted"})
    lst.refresh_from_db()
    assert Client().get(old).status_code == 404
    assert Client().get(lst.share_url()).status_code == 200


def test_public_private_public_still_works(owner, make_list) -> None:
    c = _as(owner)
    lst = make_list(owner, "Back Again")
    edit = lst.get_absolute_url() + "edit/"
    c.post(edit, {"title": "Back Again", "visibility": "private"})
    assert Client().get(lst.get_absolute_url()).status_code == 404
    c.post(edit, {"title": "Back Again", "visibility": "public"})
    assert Client().get(lst.get_absolute_url()).status_code == 200
