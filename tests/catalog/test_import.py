import httpx
import pytest

from tests.catalog.conftest import movie_payload
from thelist.catalog.importer import AdultTitleRejected, apply_details, import_movie
from thelist.catalog.models import Movie, Poster
from thelist.catalog.tmdb import TmdbUnavailable

pytestmark = pytest.mark.django_db


def _download_jobs(app) -> list[dict]:
    return [j for j in app.connector.jobs.values() if j["task_name"] == "catalog.download_poster"]


def test_import_creates_movie_and_posters(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    movie = import_movie(603)
    assert movie.title == "The Matrix"
    assert movie.genres == ["Action", "Science Fiction"]
    assert movie.imdb_id == "tt0133093"
    assert movie.runtime == 136
    assert str(movie.release_date) == "1999-03-30"
    assert movie.last_synced_at is not None
    assert movie.raw["id"] == 603
    assert sorted(movie.posters.values_list("file_path", flat=True)) == ["/p1.jpg", "/p2.jpg"]
    p2 = movie.posters.get(file_path="/p2.jpg")
    assert (p2.language, p2.width, p2.height) == ("", 2000, 3000)


def test_import_sets_default_poster_and_enqueues_download(
    tmdb_mock, procrastinate_app, django_capture_on_commit_callbacks
) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    with django_capture_on_commit_callbacks(execute=True):
        movie = import_movie(603)
    assert movie.default_poster.file_path == "/p1.jpg"
    jobs = _download_jobs(procrastinate_app)
    assert [j["args"] for j in jobs] == [{"poster_id": movie.default_poster.pk}]


def test_default_poster_outside_image_list_is_created(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload(poster_path="/other.jpg"))
    movie = import_movie(603)
    assert movie.default_poster.file_path == "/other.jpg"


def test_import_existing_makes_no_request(tmdb_mock) -> None:
    existing = Movie.objects.create(tmdb_id=603, title="The Matrix")
    assert import_movie(603) == existing
    assert tmdb_mock.requests == []


def test_import_rejects_adult(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/9", json=movie_payload(9, adult=True))
    with pytest.raises(AdultTitleRejected):
        import_movie(9)
    assert not Movie.objects.exists()


def test_import_existing_adult_rejected(tmdb_mock) -> None:
    Movie.objects.create(tmdb_id=9, title="X", is_adult=True)
    with pytest.raises(AdultTitleRejected):
        import_movie(9)


def test_import_tmdb_error_leaves_nothing(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", status=503, json={})
    with pytest.raises(TmdbUnavailable):
        import_movie(603)
    assert not Movie.objects.exists()
    assert not Poster.objects.exists()


def test_concurrent_import_yields_one_movie(tmdb_mock) -> None:
    def racing(request: httpx.Request) -> httpx.Response:
        Movie.objects.create(tmdb_id=603, title="Imported elsewhere")
        return httpx.Response(200, json=movie_payload())

    tmdb_mock.add("GET", "/3/movie/603", callback=racing)
    movie = import_movie(603)
    assert movie.title == "Imported elsewhere"
    assert Movie.objects.count() == 1


def test_apply_details_marks_removed_posters_keeps_rows(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    movie = import_movie(603)
    data = movie_payload()
    data["images"]["posters"] = data["images"]["posters"][:1]
    apply_details(movie, data)
    assert movie.posters.get(file_path="/p2.jpg").tmdb_removed is True
    assert movie.posters.get(file_path="/p1.jpg").tmdb_removed is False


def test_apply_details_returns_only_posters_needing_download(tmdb_mock) -> None:
    tmdb_mock.add("GET", "/3/movie/603", json=movie_payload())
    movie = import_movie(603)
    Poster.objects.filter(file_path="/p1.jpg").update(status=Poster.Status.READY)
    assert apply_details(movie, movie_payload()) == []


def test_missing_release_date_and_runtime_ok(tmdb_mock) -> None:
    tmdb_mock.add(
        "GET", "/3/movie/603", json=movie_payload(release_date="", runtime=None, poster_path=None)
    )
    movie = import_movie(603)
    assert movie.release_date is None
    assert movie.runtime is None
    assert movie.default_poster is None


def test_apply_details_guards_oversized_and_malformed_fields() -> None:
    movie = Movie(tmdb_id=777)
    data = movie_payload(
        title="T" * 600,
        original_title="O" * 600,
        tagline="G" * 1200,
        images={
            "posters": [
                "not-a-dict",
                {
                    "file_path": "/ok.jpg",
                    "iso_639_1": "en-US-too-long",
                    "width": -50,
                    "height": 2**32,
                    "vote_average": "bad",
                },
                {"file_path": "/" + "x" * 250 + ".jpg"},
            ]
        },
        **{
            "watch/providers": {
                "results": {
                    "NO": {
                        "flatrate": [
                            {"provider_id": 8, "provider_name": "Netflix", "logo_path": "/n.png"}
                        ]
                    },
                    "US": {
                        "flatrate": [
                            {"provider_id": 8, "provider_name": "Netflix", "logo_path": ""}
                        ]
                    },
                }
            }
        },
    )
    apply_details(movie, data)
    movie.refresh_from_db()
    assert len(movie.title) == 500
    assert len(movie.original_title) == 500
    assert len(movie.tagline) == 1000
    poster = movie.posters.get(file_path="/ok.jpg")
    assert len(poster.language) <= 10 and poster.width is None and poster.height is None
    from thelist.catalog.models import WatchProvider

    assert WatchProvider.objects.get(pk=8).logo_path == "/n.png"
