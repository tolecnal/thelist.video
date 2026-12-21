import re
from datetime import UTC, datetime, timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.utils import timezone

from thelist.catalog.models import Movie
from thelist.core import dashboard
from thelist.core.charts import line_chart_svg
from thelist.core.models import BackupRun, MetricRollup
from thelist.core.tasks import HEARTBEAT_KEY
from thelist.lists.models import Report

pytestmark = pytest.mark.django_db
URLS = ("/admin/dashboard/", "/admin/dashboard/requests/", "/admin/dashboard/tmdb/")


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


@pytest.fixture
def admin_client(make_user, passkey_for, mfa_login, settings) -> Client:  # type: ignore[no-untyped-def]
    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    passkey_for(admin)
    return mfa_login(Client(), admin)


def _card(html: str, card_id: str) -> str:
    m = re.search(rf'<section id="card-{card_id}" class="([^"]*)">(.*?)</section>', html, re.S)
    assert m, card_id
    return m.group(1) + " " + m.group(2)


def _floor(dt: datetime, minutes: int = 15) -> datetime:
    dt = dt.astimezone(UTC).replace(second=0, microsecond=0)
    return dt - timedelta(minutes=dt.minute % minutes)


def _rollup(minute: datetime, kind: str = "request", key: str = "lists:detail", **kw):  # type: ignore[no-untyped-def]
    defaults = {
        "method": "GET" if kind == "request" else "",
        "count": 1,
        "p50_ms": 10,
        "p95_ms": 20,
        "p99_ms": 30,
    }
    return MetricRollup.objects.create(
        kind=kind,
        minute=minute,
        key=key,
        **(defaults | kw),
    )


def test_dashboards_404_for_non_admins(make_user, passkey_for, settings) -> None:
    settings.ADMIN_EMAILS = ["boss@example.com"]
    regular = Client()
    regular.force_login(make_user("someone@example.com"))
    no_mfa = Client()
    no_mfa.force_login(make_user("boss@example.com"))
    for c in (Client(), regular, no_mfa):
        for url in URLS:
            assert c.get(url).status_code == 404, url


def _failed_job() -> None:
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status, attempts)"
            " VALUES ('default', 'x.y', '{}', 'failed', 1) RETURNING id"
        )
        job_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, 'failed', now())",
            [job_id],
        )


def test_dashboard_cards(admin_client, make_user, make_list, make_movie) -> None:
    cache.set(HEARTBEAT_KEY, (timezone.now() - timedelta(minutes=2)).isoformat(), 900)
    _failed_job()
    flagged = make_movie(9, "Gone")
    Movie.objects.filter(pk=flagged.pk).update(tmdb_missing=True)
    Report.objects.create(list=make_list(make_user("o@example.com")), reporter=None, reason="spam")
    then = timezone.now() - timedelta(hours=30)
    BackupRun.objects.create(started_at=then, finished_at=then, status="success")
    BackupRun.objects.create(
        started_at=timezone.now(),
        finished_at=timezone.now(),
        status="failed",
        message="repository unreachable",
    )
    html = admin_client.get("/admin/dashboard/").content.decode()
    assert "status-ok" in _card(html, "heartbeat")
    jobs = _card(html, "jobs")
    assert ">1<" in jobs and "status=failed" in jobs and "status-bad" in jobs
    assert ">1<" in _card(html, "flagged") and "tmdb_missing__exact=1" in _card(html, "flagged")
    assert ">1<" in _card(html, "reports")
    backup = _card(html, "backup")
    assert "status-bad" in backup and "repository unreachable" in backup
    assert 'href="/admin/dashboard/"' in admin_client.get("/admin/").content.decode()


def test_backup_card_ok_when_recent(admin_client) -> None:
    html = admin_client.get("/admin/dashboard/").content.decode()
    assert "status-bad" in _card(html, "backup")  # never backed up
    assert "status-bad" in _card(html, "heartbeat")  # no worker seen
    now = timezone.now() - timedelta(hours=1)
    BackupRun.objects.create(started_at=now, finished_at=now, status="success", db_bytes=10)
    html = admin_client.get("/admin/dashboard/").content.decode()
    assert "status-ok" in _card(html, "backup")


def test_dashboard_and_site_setting_survive_valkey_outage(admin_client, monkeypatch) -> None:
    from django.core.cache import cache

    from thelist.core.models import SiteSetting

    def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ConnectionError("valkey down")

    monkeypatch.setattr(cache, "get", _boom)
    monkeypatch.setattr(cache, "delete", _boom)
    r = admin_client.get("/admin/dashboard/")
    assert r.status_code == 200
    assert "unknown" in _card(r.content.decode(), "heartbeat")
    setting = SiteSetting.objects.create(key="ratelimit.browse", value="99/m")
    setting.delete()


def test_requests_dashboard_ranges(admin_client) -> None:
    now = timezone.now()
    _rollup(_floor(now - timedelta(hours=1)), count=2)
    _rollup(_floor(now - timedelta(hours=1)) + timedelta(minutes=1), count=3)
    _rollup(_floor(now - timedelta(days=3), 120), count=4)
    _rollup(_floor(now - timedelta(days=20), 360), count=5)
    _rollup(_floor(now - timedelta(days=40), 360), count=6)
    assert [b["count"] for b in dashboard.bucketed("request", "24h")] == [5]
    assert [b["count"] for b in dashboard.bucketed("request", "7d")] == [4, 5]
    assert [b["count"] for b in dashboard.bucketed("request", "30d")] == [5, 4, 5]
    r = admin_client.get("/admin/dashboard/requests/?range=bogus")
    assert r.status_code == 200 and r.context["range"] == "24h"
    html = r.content.decode()
    assert "lists:detail" in html and "<svg" in html
    assert admin_client.get("/admin/dashboard/requests/?range=30d").context["range"] == "30d"


def test_weighted_percentiles() -> None:
    minute = _floor(timezone.now() - timedelta(hours=2))
    _rollup(minute, count=1, p50_ms=10, p95_ms=100, p99_ms=100)
    _rollup(minute + timedelta(minutes=1), key="other", count=3, p50_ms=20, p95_ms=200, p99_ms=300)
    [b] = dashboard.bucketed("request", "24h")
    assert (b["count"], b["p50"], b["p95"], b["p99"]) == (4, 17.5, 175.0, 250.0)
    [only] = dashboard.bucketed("request", "24h", key="other")
    assert only["count"] == 3


def test_chart_svg_no_inline_style_and_empty_state() -> None:
    t0 = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    svg = line_chart_svg(
        {"req/min": [(t0, 1.0), (t0 + timedelta(minutes=15), 4.0)], "<b>": [(t0, 2.0)]},
        unit="ms",
        title="Latency",
    )
    assert svg.startswith("<svg") and "<polyline" in svg and "<title>req/min</title>" in svg
    assert 'aria-label="Latency"' in svg
    assert "style=" not in svg and "<b>" not in svg and "&lt;b&gt;" in svg
    assert "4 ms" in svg and "0 ms" in svg
    empty = line_chart_svg({}, title="Empty chart")
    assert 'aria-label="Empty chart"' in empty


def test_requests_dashboard_empty_row_colspan_matches_columns(admin_client) -> None:
    html = admin_client.get("/admin/dashboard/requests/").content.decode()
    assert 'colspan="4"' in html and 'colspan="6"' not in html
    empty = line_chart_svg({})
    assert "No data" in empty and "style=" not in empty
    assert "No data" in line_chart_svg({"x": []})


def test_tmdb_dashboard_shows_429_and_retries(admin_client) -> None:
    minute = _floor(timezone.now() - timedelta(hours=1))
    _rollup(minute, kind="tmdb", key="movie", count=10, status_429=3, retries=7, errors=1)
    r = admin_client.get("/admin/dashboard/tmdb/")
    assert r.status_code == 200
    html = r.content.decode()
    assert "movie" in html
    [row] = r.context["top"]
    assert (row["key"], row["count"], row["status_429"], row["retries"]) == ("movie", 10, 3, 7)
    assert "429" in html and "Retries" in html


def test_tmdb_dashboard_shows_api_vs_cdn_summary_by_caller_and_daily(admin_client) -> None:
    now = timezone.now()
    m1 = _floor(now - timedelta(hours=1))
    m2 = _floor(now - timedelta(days=2))
    _rollup(m1, kind="tmdb", key="/3/movie/{id}", method="refresh_movie", count=12, errors=1)
    _rollup(m1, kind="tmdb", key="/3/search/movie", method="search", count=5)
    _rollup(m1, kind="tmdb", key="image", method="download_poster", count=40)
    _rollup(m2, kind="tmdb", key="/3/movie/changes", method="check_changes", count=80)

    # Overview dashboard shows last 24h API calls (excluding CDN images).
    overview = admin_client.get("/admin/dashboard/").content.decode()
    usage_card = _card(overview, "tmdb-usage")
    assert ">17<" in usage_card
    assert "/admin/dashboard/tmdb/" in usage_card

    # TMDB dashboard 7d splits API token calls vs CDN images, breaks down by caller & day.
    r = admin_client.get("/admin/dashboard/tmdb/?range=7d")
    assert r.status_code == 200
    summary = r.context["tmdb_summary"]
    assert summary["api_calls"] == 97
    assert summary["image_calls"] == 40
    by_source = {row["source"]: row["count"] for row in r.context["tmdb_by_source"]}
    assert by_source["check_changes"] == 80
    assert by_source["refresh_movie"] == 12
    assert by_source["search"] == 5
    assert by_source["download_poster"] == 40
    assert len(r.context["tmdb_daily"]) == 2
    html = r.content.decode()
    assert "By caller" in html
    assert "Daily usage" in html
    assert "refresh_movie" in html
    assert "check_changes" in html
