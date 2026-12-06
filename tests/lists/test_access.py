import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import Http404

from thelist.lists import access
from thelist.lists.models import MovieList

pytestmark = pytest.mark.django_db
V = MovieList.Visibility


def test_public_lists_only_public(user, make_list) -> None:
    pub = make_list(user, visibility=V.PUBLIC)
    make_list(user, visibility=V.UNLISTED)
    make_list(user, visibility=V.PRIVATE)
    assert list(access.public_lists()) == [pub]


@pytest.mark.parametrize(
    ("visibility", "who", "visible"),
    [
        (V.PUBLIC, "owner", True),
        (V.PUBLIC, "other", True),
        (V.PUBLIC, "anon", True),
        (V.UNLISTED, "owner", True),
        (V.UNLISTED, "other", False),
        (V.UNLISTED, "anon", False),
        (V.PRIVATE, "owner", True),
        (V.PRIVATE, "other", False),
        (V.PRIVATE, "anon", False),
    ],
)
def test_get_by_short_id_rules(make_user, make_list, visibility, who, visible) -> None:
    owner = make_user("owner@example.com")
    viewer = {"owner": owner, "other": make_user("x@example.com"), "anon": AnonymousUser()}[who]
    lst = make_list(owner, visibility=visibility)
    if visible:
        assert access.get_list_by_short_id(viewer, lst.short_id) == lst
    else:
        with pytest.raises(Http404):
            access.get_list_by_short_id(viewer, lst.short_id)


@pytest.mark.parametrize(
    ("visibility", "who", "visible"),
    [
        (V.PUBLIC, "anon", True),
        (V.UNLISTED, "anon", True),
        (V.UNLISTED, "other", True),
        (V.PRIVATE, "owner", True),
        (V.PRIVATE, "other", False),
        (V.PRIVATE, "anon", False),
    ],
)
def test_get_by_token_rules(make_user, make_list, visibility, who, visible) -> None:
    owner = make_user("owner@example.com")
    viewer = {"owner": owner, "other": make_user("x@example.com"), "anon": AnonymousUser()}[who]
    lst = make_list(owner, visibility=visibility)
    if visible:
        assert access.get_list_by_token(viewer, lst.share_token) == lst
    else:
        with pytest.raises(Http404):
            access.get_list_by_token(viewer, lst.share_token)


def test_unknown_ids_404(user) -> None:
    for fn, arg in ((access.get_list_by_short_id, "nope1234"), (access.get_list_by_token, "x")):
        with pytest.raises(Http404):
            fn(user, arg)


def test_get_owned_list_404_for_others(make_user, make_list) -> None:
    owner = make_user("owner@example.com")
    lst = make_list(owner, visibility=V.PUBLIC)
    assert access.get_owned_list(owner, lst.short_id) == lst
    for viewer in (make_user("x@example.com"), AnonymousUser()):
        with pytest.raises(Http404):
            access.get_owned_list(viewer, lst.short_id)


def test_visible_items_hide_adult(user, make_list, make_movie) -> None:
    ok, adult = make_movie(1), make_movie(2, is_adult=True)
    lst = make_list(user, movies=[ok, adult])
    assert [i.movie for i in access.visible_items(lst)] == [ok]
