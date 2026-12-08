import pytest
from django.test import Client

from thelist.lists.models import MovieList

pytestmark = pytest.mark.django_db
V = MovieList.Visibility
HX = {"HX-Request": "true"}


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


def _signed_in(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(user)
    return c


def test_home_shows_public_only(owner, make_list, make_movie) -> None:
    make_list(owner, "Shown Public", movies=[make_movie(1, "Visible Film")])
    make_list(owner, "Hidden Unlisted", visibility=V.UNLISTED)
    make_list(owner, "Hidden Private", visibility=V.PRIVATE)
    r = Client().get("/")
    assert r.status_code == 200
    html = r.content.decode()
    assert "Shown Public" in html and "Visible Film" in html
    assert "Hidden Unlisted" not in html and "Hidden Private" not in html
    assert owner.public_name in html and "owner@example.com" not in html


def test_home_caps_at_24_and_counts_visible_items(owner, make_list, make_movie) -> None:
    for i in range(30):
        make_list(owner, f"List number {i:02d}")
    make_list(owner, "Counted", movies=[make_movie(1), make_movie(2, is_adult=True)])
    html = Client().get("/").content.decode()
    assert html.count("data-list-card") == 24
    assert "1 movie" in html


def test_home_your_lists_for_owner(owner, make_user, make_list) -> None:
    make_list(owner, "My Private One", visibility=V.PRIVATE)
    html = _signed_in(owner).get("/").content.decode()
    assert "My Private One" in html and "/lists/new/" in html
    other = _signed_in(make_user("x@example.com")).get("/").content.decode()
    assert "My Private One" not in other


def test_home_query_count_is_bounded(
    owner, make_list, make_movie, django_assert_max_num_queries
) -> None:
    for i in range(10):
        make_list(owner, f"L{i}", movies=[make_movie(100 + i * 5 + j) for j in range(4)])
    with django_assert_max_num_queries(12):
        Client().get("/")


def test_profile_public_lists_only(owner, make_list) -> None:
    make_list(owner, "Profile Public")
    make_list(owner, "Profile Unlisted", visibility=V.UNLISTED)
    make_list(owner, "Profile Private", visibility=V.PRIVATE)
    r = Client().get(f"/p/{owner.pk}/")
    assert r.status_code == 200
    html = r.content.decode()
    assert "Profile Public" in html and owner.public_name in html
    assert "Profile Unlisted" not in html and "Profile Private" not in html


def test_profile_empty_and_unknown(make_user) -> None:
    quiet = make_user("quiet@example.com")
    # No public lists: hidden from others (it would reveal the display name), shown to its owner.
    assert Client().get(f"/p/{quiet.pk}/").status_code == 404
    me = Client()
    me.force_login(quiet)
    assert me.get(f"/p/{quiet.pk}/").status_code == 200
    assert Client().get("/p/999999/").status_code == 404
    quiet.is_active = False
    quiet.save()
    assert Client().get(f"/p/{quiet.pk}/").status_code == 404


def test_profile_no_email(owner, make_list) -> None:
    make_list(owner)
    assert "owner@example.com" not in Client().get(f"/p/{owner.pk}/").content.decode()


def test_list_page_links_profile(owner, make_list) -> None:
    lst = make_list(owner)
    assert f'href="/p/{owner.pk}/"' in Client().get(lst.get_absolute_url()).content.decode()


def test_movie_page_public_lists_only(owner, make_list, make_movie) -> None:
    m = make_movie(1, "Shared Film")
    make_list(owner, "Pub With Film", movies=[m])
    make_list(owner, "Unl With Film", visibility=V.UNLISTED, movies=[m])
    make_list(owner, "Priv With Film", visibility=V.PRIVATE, movies=[m])
    html = Client().get(m.get_absolute_url()).content.decode()
    assert "Pub With Film" in html
    assert "Unl With Film" not in html and "Priv With Film" not in html


def test_movie_page_caps_lists_at_12(owner, make_list, make_movie) -> None:
    m = make_movie(1)
    for i in range(15):
        make_list(owner, f"Has it {i}", movies=[m])
    assert Client().get(m.get_absolute_url()).content.decode().count("data-list-card") == 12


def test_sitemap_public_lists_and_their_movies(owner, make_list, make_movie) -> None:
    in_public = make_movie(1, "In Public")
    only_private = make_movie(2, "Only Private")
    adult = make_movie(3, "Adult", is_adult=True)
    pub = make_list(owner, "Pub", movies=[in_public, adult])
    unl = make_list(owner, "Unl", visibility=V.UNLISTED, movies=[only_private])
    priv = make_list(owner, "Priv", visibility=V.PRIVATE, movies=[only_private])
    r = Client().get("/sitemap.xml")
    assert r.status_code == 200 and r["Content-Type"].startswith("application/xml")
    xml = r.content.decode()
    assert f"http://testserver{pub.get_absolute_url()}" in xml
    assert in_public.get_absolute_url() in xml
    for absent in (unl.short_id, unl.share_token, priv.short_id):
        assert absent not in xml
    assert only_private.get_absolute_url() not in xml and adult.get_absolute_url() not in xml
    assert "<lastmod>" in xml


def test_robots_txt() -> None:
    r = Client().get("/robots.txt")
    assert r.status_code == 200 and r["Content-Type"].startswith("text/plain")
    body = r.content.decode()
    for path in ("/accounts/", "/admin/", "/movies/search/", "/lists/"):
        assert f"Disallow: {path}\n" in body
    # Unlisted pages stay crawlable for link-preview bots; noindex keeps them out of search.
    assert "Disallow: /u/" not in body
    assert "Sitemap: http://testserver/sitemap.xml" in body


def test_logo_links_home() -> None:
    assert 'href="/" class="text-lg font-bold' in Client().get("/about/").content.decode()


def test_private_list_invisible_everywhere(
    owner, make_user, make_list, make_movie, passkey_for, mfa_login, settings, _media_tmp
) -> None:
    from thelist.lists import tasks

    secret_movie = make_movie(4242, "SECRET-MOVIE")
    lst = make_list(owner, "SECRET-TITLE", visibility=V.PUBLIC, movies=[secret_movie])
    tasks.render_og(list_id=lst.pk)
    lst.refresh_from_db()
    og_path = _media_tmp / lst.og_image
    assert og_path.exists()
    # Going private through the editor takes the preview image with it.
    _signed_in(owner).post(
        lst.get_absolute_url() + "edit/", {"title": "SECRET-TITLE", "visibility": "private"}
    )
    lst.refresh_from_db()
    assert lst.visibility == V.PRIVATE and not og_path.exists()

    anon = Client()
    stranger = _signed_in(make_user("stranger@example.com"))
    for c in (anon, stranger):
        for url in ("/", f"/p/{owner.pk}/", secret_movie.get_absolute_url(), "/sitemap.xml"):
            html = c.get(url).content.decode()
            assert "SECRET-TITLE" not in html, url
            assert lst.short_id not in html, url
        assert "SECRET-MOVIE" not in c.get("/sitemap.xml").content.decode()
        item = lst.items.get()
        base = f"/lists/{lst.short_id}"
        for method, url, data in (
            ("get", lst.get_absolute_url(), {}),
            ("get", lst.share_url(), {}),
            ("get", lst.get_absolute_url() + "edit/", {}),
            ("post", lst.get_absolute_url() + "delete/", {"confirm": "yes"}),
            ("post", lst.get_absolute_url() + "token/", {}),
            ("get", f"{base}/search/?q=x", {}),
            ("post", f"{base}/items/", {"tmdb_id": 4242}),
            ("post", f"{base}/items/order/", {"item": [item.pk]}),
            ("post", f"{base}/items/{item.pk}/move/", {"direction": "up"}),
            ("post", f"{base}/items/{item.pk}/remove/", {}),
            ("post", f"{base}/items/{item.pk}/note/", {"note": "x"}),
            ("get", f"{base}/items/{item.pk}/posters/", {}),
        ):
            r = getattr(c, method)(url, data, headers=HX)
            expected = (302, 404) if c is anon and r.status_code == 302 else (404,)
            assert r.status_code in expected, (url, r.status_code)
            if r.status_code == 302:
                assert "/accounts/login/" in r["Location"]
    assert MovieList.objects.filter(pk=lst.pk, title="SECRET-TITLE").exists()

    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    passkey_for(admin)
    ac = mfa_login(Client(), admin)
    changelist = ac.get("/admin/lists/movielist/")
    assert changelist.status_code == 200
    assert "(private list)" in changelist.content.decode()
    change = ac.get(f"/admin/lists/movielist/{lst.pk}/change/")
    assert change.status_code == 200
    for html in (changelist.content.decode(), change.content.decode()):
        assert "SECRET-MOVIE" not in html
        assert "SECRET-TITLE" not in html


@pytest.fixture
def _media_tmp(settings, tmp_path):  # type: ignore[no-untyped-def]
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


def test_movie_page_cards_count_all_movies(owner, make_list, make_movie) -> None:
    m = make_movie(1)
    make_list(owner, "Three", movies=[m, make_movie(2), make_movie(3)])
    html = Client().get(m.get_absolute_url()).content.decode()
    assert "3 movies" in html and "1 movie" not in html
