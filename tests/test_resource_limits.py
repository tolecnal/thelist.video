"""Security review fixes: resource limits (crafted numbers, queues, exports, imports, IPv6)."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from tests.conftest import record_reauthentication
from thelist.accounts.models import DataExport
from thelist.catalog.models import Poster
from thelist.core import ratelimit as rl
from thelist.lists.models import ListImport, MovieList, WatchSession

pytestmark = pytest.mark.django_db
HUGE = "9" * 5000  # int() refuses more than 4300 digits: a 500 if not checked first
HX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> None:
    cache.clear()


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(user)
    return c


# ---- Crafted numbers are rejected, never a 500


def test_parse_id_bounds() -> None:
    from thelist.core.params import parse_id

    assert parse_id("42") == 42
    assert parse_id(" 42 ") is None
    assert parse_id("") is None
    assert parse_id(None) is None
    assert parse_id("²") is None
    assert parse_id("-1") is None
    assert parse_id("9" * 18) == int("9" * 18)
    assert parse_id("9" * 19) is None
    assert parse_id(HUGE) is None


def test_huge_card_items_param(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, movies=[make_movie(1)])
    url = lst.get_absolute_url()
    assert Client().get(url, {"items": HUGE}).status_code == 200
    assert Client().get(url + "card.jpg", {"items": HUGE}).status_code != 500


def test_huge_watch_param(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, movies=[make_movie(1)])
    WatchSession.objects.create(user=owner, list=lst, name="Run")
    assert _as(owner).get(lst.get_absolute_url(), {"watch": HUGE}).status_code == 200


def test_huge_diary_year(owner) -> None:  # type: ignore[no-untyped-def]
    assert _as(owner).get("/diary/", {"year": HUGE}).status_code == 200


def test_huge_watch_toggle_movie(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, movies=[make_movie(1)])
    session = WatchSession.objects.create(user=owner, list=lst, name="Run")
    r = _as(owner).post(f"/lists/watch/{session.pk}/toggle/", {"movie_id": HUGE})
    assert r.status_code == 404


def test_huge_cover_poster(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, movies=[make_movie(1)])
    r = _as(owner).post(
        lst.get_absolute_url() + "edit/",
        {"title": lst.title, "visibility": lst.visibility, "cover_poster": HUGE},
    )
    assert r.status_code in (200, 302)


def test_huge_import_tmdb_id(owner, make_list) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner)
    upload = SimpleUploadedFile("x.csv", f"tmdb_id,title\n{HUGE},Alien\n".encode())
    r = _as(owner).post(f"/lists/{lst.short_id}/import/", {"csv_file": upload})
    assert r.status_code in (200, 302)
    job = ListImport.objects.get()
    assert job.entries == [{"title": "Alien"}]


def test_huge_order_id(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, movies=[make_movie(1)])
    r = _as(owner).post(f"/lists/{lst.short_id}/items/order/", {"item": [HUGE]})
    assert r.status_code == 400


# ---- List pages never load the raw TMDB payload (tens of KB per movie)


def test_list_page_does_not_load_raw_tmdb_data(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    lst = make_list(owner, movies=[make_movie(i) for i in range(1, 4)])
    with CaptureQueriesContext(connection) as queries:
        assert Client().get(lst.get_absolute_url()).status_code == 200
    movie_sql = [q["sql"] for q in queries if '"catalog_movie"' in q["sql"]]
    assert movie_sql
    assert not any('"catalog_movie"."raw"' in sql for sql in movie_sql)


def test_browse_cards_do_not_load_raw_tmdb_data(owner, make_list, make_movie) -> None:  # type: ignore[no-untyped-def]
    make_list(owner, movies=[make_movie(i) for i in range(1, 4)])
    with CaptureQueriesContext(connection) as queries:
        assert Client().get("/").status_code == 200
    assert not any('"catalog_movie"."raw"' in q["sql"] for q in queries)


# ---- List pages have their own rate limit


def test_list_page_rate_limited(owner, make_list, settings) -> None:  # type: ignore[no-untyped-def]
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key="ratelimit.list_view", defaults={"value": "2/m"})
    cache.clear()
    public = make_list(owner, "Public")
    unlisted = make_list(owner, "Unlisted", visibility=MovieList.Visibility.UNLISTED)
    for url in (public.get_absolute_url(), f"/u/{unlisted.share_token}/"):
        cache.clear()
        c = Client()
        assert c.get(url).status_code in (200, 302)
        assert c.get(url).status_code in (200, 302)
        assert c.get(url).status_code == 429


# ---- The poster picker queues only the posters it shows; mail goes first


def test_picker_queues_at_most_what_it_shows(
    owner, make_list, make_movie, procrastinate_app, django_capture_on_commit_callbacks, settings
) -> None:  # type: ignore[no-untyped-def]
    from thelist.lists import item_views

    movie = make_movie(1, "Alien")
    for i in range(item_views.PICKER_MAX + 25):
        movie.posters.create(file_path=f"/p{i}.jpg", vote_average=i % 10)
    lst = make_list(owner, movies=[movie])
    item = lst.items.get()
    with django_capture_on_commit_callbacks(execute=True):
        r = _as(owner).get(f"/lists/{lst.short_id}/items/{item.pk}/posters/", headers=HX)
    assert r.status_code == 200
    queued = [
        j["args"]["poster_id"]
        for j in procrastinate_app.connector.jobs.values()
        if j["task_name"] == "catalog.download_poster"
    ]
    assert 0 < len(queued) <= item_views.PICKER_MAX
    shown = set(
        movie.posters.exclude(status=Poster.Status.FAILED)
        .order_by("-vote_average", "pk")
        .values_list("pk", flat=True)[: item_views.PICKER_MAX]
    )
    assert set(queued) <= shown


def test_mail_jobs_run_before_background_work(
    procrastinate_app, settings, django_capture_on_commit_callbacks
) -> None:  # type: ignore[no-untyped-def]
    from django.core.mail import send_mail

    from thelist.catalog.tasks import queue_download

    settings.MAILERS = {
        "default": {"BACKEND": "thelist.mail.backends.QueuedEmailBackend"},
        "delivery": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"},
    }
    send_mail("Your code", "123456", None, ["a@example.com"])
    with django_capture_on_commit_callbacks(execute=True):
        queue_download(12345)
    jobs = list(procrastinate_app.connector.jobs.values())
    mail = next(j for j in jobs if j["task_name"] == "mail.deliver")
    others = [j for j in jobs if j["task_name"] != "mail.deliver"]
    assert others
    assert all(mail["priority"] > j["priority"] for j in others)


# ---- Exports: one per person, payload loaded only to download, stuck ones fail


def _fresh(user) -> Client:  # type: ignore[no-untyped-def]
    return record_reauthentication(_as(user), user)


def test_new_export_replaces_old_ones(owner) -> None:  # type: ignore[no-untyped-def]
    old = DataExport.objects.create(user=owner, status=DataExport.Status.READY)
    r = _fresh(owner).post("/accounts/export/", headers=HX)
    assert r.status_code == 200
    assert not DataExport.objects.filter(pk=old.pk).exists()
    assert DataExport.objects.filter(user=owner).count() == 1


def test_export_already_being_prepared_is_reused(owner) -> None:  # type: ignore[no-untyped-def]
    pending = DataExport.objects.create(user=owner)
    r = _fresh(owner).post("/accounts/export/", headers=HX)
    assert r.status_code == 200
    assert list(DataExport.objects.filter(user=owner)) == [pending]


def test_export_status_does_not_load_payload(owner) -> None:  # type: ignore[no-untyped-def]
    DataExport.objects.create(
        user=owner,
        status=DataExport.Status.READY,
        payload=DataExport.encrypt_payload({"x": "y" * 1000}),
    )
    with CaptureQueriesContext(connection) as queries:
        assert _as(owner).get("/accounts/export/status/", headers=HX).status_code == 200
    export_sql = [q["sql"] for q in queries if '"accounts_dataexport"' in q["sql"]]
    assert export_sql
    assert not any('"accounts_dataexport"."payload"' in sql for sql in export_sql)


def test_export_download_rate_limited(owner) -> None:  # type: ignore[no-untyped-def]
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key="ratelimit.export_download", defaults={"value": "1/h"})
    cache.clear()
    export = DataExport.objects.create(
        user=owner, status=DataExport.Status.READY, payload=DataExport.encrypt_payload({"a": 1})
    )
    c = _fresh(owner)
    url = f"/accounts/export/{export.pk}/download/"
    first = c.get(url)
    assert first.status_code == 200
    assert first.json() == {"a": 1}
    assert c.get(url).status_code == 429


def test_stuck_pending_export_fails(owner) -> None:  # type: ignore[no-untyped-def]
    from thelist.accounts.tasks import prune_exports

    stuck = DataExport.objects.create(user=owner)
    DataExport.objects.filter(pk=stuck.pk).update(created_at=timezone.now() - timedelta(hours=2))
    recent = DataExport.objects.create(user=owner)
    prune_exports(timestamp=0)
    stuck.refresh_from_db()
    recent.refresh_from_db()
    assert stuck.status == DataExport.Status.FAILED
    assert recent.status == DataExport.Status.PENDING


# ---- Imports: their own rate group; a failed (stale) job never runs later


def test_import_has_its_own_rate_limit(owner, make_list) -> None:  # type: ignore[no-untyped-def]
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key="ratelimit.import", defaults={"value": "1/h"})
    cache.clear()
    lst = make_list(owner)
    c = _as(owner)
    url = f"/lists/{lst.short_id}/import/"
    assert c.post(url, {"raw_lines": "tt0078748"}, headers=HX).status_code == 200
    ListImport.objects.all().delete()
    assert c.post(url, {"raw_lines": "tt0078748"}, headers=HX).status_code == 429


def test_stale_failed_import_is_not_run(owner, make_list) -> None:  # type: ignore[no-untyped-def]
    from thelist.lists.transfer import process_import_job

    lst = make_list(owner)
    job = ListImport.objects.create(
        list=lst,
        user=owner,
        status=ListImport.Status.FAILED,
        total_rows=1,
        entries=[{"imdb_id": "tt0078748"}],
        errors=["stale"],
    )

    class NoTmdb:
        def __getattr__(self, name):  # type: ignore[no-untyped-def]
            raise AssertionError("a failed import must not call TMDB")

    process_import_job(job.pk, client=NoTmdb())  # type: ignore[arg-type]
    job.refresh_from_db()
    assert job.status == ListImport.Status.FAILED
    assert job.errors == ["stale"]


def test_import_cap_locks_the_user(owner, make_list) -> None:  # type: ignore[no-untyped-def]
    """Two uploads at once must not both pass the cap: the check holds a row lock."""
    lst = make_list(owner)
    with CaptureQueriesContext(connection) as queries:
        r = _as(owner).post(f"/lists/{lst.short_id}/import/", {"raw_lines": "tt0078748"})
    assert r.status_code == 302
    assert any('"accounts_user"' in q["sql"] and "FOR UPDATE" in q["sql"] for q in queries)


# ---- IPv6 clients are limited per /64, the block one subscriber gets


@rl.ratelimit("test6", "ratelimit.search")
def _view(request):  # type: ignore[no-untyped-def]
    return HttpResponse("ok")


def test_ipv6_rate_limit_per_64() -> None:
    from thelist.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key="ratelimit.search", defaults={"value": "2/m"})
    cache.clear()

    def req(ip: str):  # type: ignore[no-untyped-def]
        r = RequestFactory().get("/x", REMOTE_ADDR=ip)
        r.user = AnonymousUser()
        return r

    assert _view(req("2001:db8:1:2::1")).status_code == 200
    assert _view(req("2001:db8:1:2:ffff::9")).status_code == 200
    assert _view(req("2001:db8:1:2:abcd::5")).status_code == 429
    assert _view(req("2001:db8:1:3::1")).status_code == 200  # another /64
    assert _view(req("203.0.113.9")).status_code == 200


# ---- Request bodies are capped at the proxy, before the app spools them


def test_caddy_caps_request_bodies() -> None:
    import re
    from pathlib import Path

    caddy = (Path(__file__).resolve().parents[1] / "docker/Caddyfile").read_text()
    app_block = caddy[caddy.index("\thandle {") :]
    match = re.search(r"request_body\s*\{\s*max_size\s+(\d+)([KM]B)\s*\}", app_block)
    assert match, "the app's handle block must cap request bodies"
    size = int(match.group(1)) * (1024 if match.group(2) == "KB" else 1024 * 1024)
    from thelist.lists.transfer import MAX_IMPORT_BYTES

    assert MAX_IMPORT_BYTES + 128 * 1024 <= size <= 2 * 1024 * 1024
