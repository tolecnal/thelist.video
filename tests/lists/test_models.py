import pytest
from django.contrib.admin.sites import site
from django.db import IntegrityError

from thelist.lists.models import ListItem, MovieList

pytestmark = pytest.mark.django_db


def test_short_id_and_token_set_on_create(user) -> None:
    a = MovieList.objects.create(owner=user, title="A")
    b = MovieList.objects.create(owner=user, title="B")
    assert len(a.short_id) == 8 and a.short_id.isalnum() and a.short_id == a.short_id.lower()
    assert a.short_id != b.short_id
    assert len(a.share_token) >= 20 and a.share_token != b.share_token
    assert a.visibility == MovieList.Visibility.PRIVATE


def test_slug_from_title_and_fallback(user) -> None:
    assert MovieList.objects.create(owner=user, title="Christmas Favourites").slug == (
        "christmas-favourites"
    )
    assert MovieList.objects.create(owner=user, title="!!!").slug == "list"


def test_urls(user) -> None:
    lst = MovieList.objects.create(owner=user, title="Best Of")
    assert lst.get_absolute_url() == f"/l/best-of-{lst.short_id}/"
    assert lst.share_url() == f"/u/{lst.share_token}/"
    assert lst.canonical_url() == lst.get_absolute_url()
    lst.visibility = MovieList.Visibility.UNLISTED
    assert lst.canonical_url() == lst.share_url()


def test_regenerate_token_changes_it(user) -> None:
    lst = MovieList.objects.create(owner=user, title="A")
    old = lst.share_token
    lst.regenerate_token()
    lst.refresh_from_db()
    assert lst.share_token != old


def test_item_unique_per_list(user, make_movie) -> None:
    lst = MovieList.objects.create(owner=user, title="A")
    m = make_movie(1)
    ListItem.objects.create(list=lst, movie=m, position=0)
    with pytest.raises(IntegrityError):
        ListItem.objects.create(list=lst, movie=m, position=1)


def test_display_poster_falls_back_to_default(user, make_movie) -> None:
    lst = MovieList.objects.create(owner=user, title="A")
    m = make_movie(1)
    item = ListItem.objects.create(list=lst, movie=m, position=0)
    assert item.display_poster == m.default_poster
    other = m.posters.create(file_path="/other.jpg")
    item.poster = other
    assert item.display_poster == other


def test_admin_has_no_items_inline() -> None:
    model_admin = site._registry[MovieList]
    assert not model_admin.inlines
    assert "description" not in (model_admin.fields or ())
    assert "description" not in model_admin.get_fields(None)  # type: ignore[arg-type]
