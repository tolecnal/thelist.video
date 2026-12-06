import pytest
from django.db import IntegrityError

from tests.conftest import PROD_DB, load_settings
from thelist.catalog.models import Movie, Poster


@pytest.mark.django_db
def test_visible_excludes_adult() -> None:
    Movie.objects.create(tmdb_id=1, title="A")
    Movie.objects.create(tmdb_id=2, title="B", is_adult=True)
    assert list(Movie.objects.visible().values_list("tmdb_id", flat=True)) == [1]


@pytest.mark.django_db
def test_slug_from_title() -> None:
    m = Movie.objects.create(tmdb_id=603, title="The Matrix")
    assert m.slug == "the-matrix"


@pytest.mark.django_db
def test_poster_file_path_unique_per_movie() -> None:
    m = Movie.objects.create(tmdb_id=1, title="A")
    other = Movie.objects.create(tmdb_id=2, title="B")
    Poster.objects.create(movie=m, file_path="/a.jpg")
    Poster.objects.create(movie=other, file_path="/a.jpg")
    with pytest.raises(IntegrityError):
        Poster.objects.create(movie=m, file_path="/a.jpg")


def test_tmdb_token_required_in_production() -> None:
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "TMDB_READ_TOKEN": "",
        }
    )
    assert r.returncode != 0
    assert "TMDB_READ_TOKEN" in r.stderr
