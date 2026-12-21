"""Admin dashboards (spec §13): health cards and request / TMDB performance charts.

Mounted by ThelistAdminSite.get_urls, so every view is behind the admin allowlist + MFA.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from django.core.cache import cache
from django.db.models import DateTimeField, F, FloatField, Func, Q, Sum, Value
from django.db.models.functions import Cast, TruncDate
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.safestring import mark_safe

from thelist.core.charts import line_chart_svg
from thelist.core.models import BackupRun, MetricRollup
from thelist.core.site_settings import get_setting

RANGES = {
    "24h": (timedelta(hours=24), timedelta(minutes=15)),
    "7d": (timedelta(days=7), timedelta(hours=2)),
    "30d": (timedelta(days=30), timedelta(hours=6)),
}
ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)
HEARTBEAT_MAX_AGE = timedelta(minutes=15)
BACKUP_MAX_AGE = timedelta(hours=26)


class DateBin(Func):
    function = "date_bin"
    output_field = DateTimeField()


def _weighted(field: str) -> Any:
    return Sum(Cast(F(field), FloatField()) * F("count"))


def _finish(row: dict[str, Any]) -> dict[str, Any]:
    """Rename the ``s_`` sums (prefixed so they don't shadow the fields they sum)."""
    out = {k: v for k, v in row.items() if not k.startswith("s_")}
    for name in ("count", "errors", "status_4xx", "status_429", "retries"):
        out[name] = row[f"s_{name}"] or 0
    count = out["count"]
    for p in ("p50", "p95", "p99"):
        out[p] = (row[f"s_{p}"] or 0) / count if count else 0.0
    out["error_pct"] = 100 * out["errors"] / count if count else 0.0
    return out


SUMS = {
    "s_count": Sum("count"),
    "s_errors": Sum("errors"),
    "s_status_4xx": Sum("status_4xx"),
    "s_status_429": Sum("status_429"),
    "s_retries": Sum("retries"),
    "s_p50": _weighted("p50_ms"),
    "s_p95": _weighted("p95_ms"),
    "s_p99": _weighted("p99_ms"),
}


def _rows(kind: str, range_key: str, key: str | None = None) -> Any:
    span, _ = RANGES[range_key]
    rows = MetricRollup.objects.filter(kind=kind, minute__gte=timezone.now() - span)
    return rows.filter(key=key) if key is not None else rows


def bucketed(kind: str, range_key: str, key: str | None = None) -> list[dict[str, Any]]:
    """Per-bucket sums; percentiles are the count-weighted mean of the minute values."""
    _, step = RANGES[range_key]
    rows = (
        _rows(kind, range_key, key)
        .annotate(bucket=DateBin(Value(step), F("minute"), Value(ORIGIN)))
        .values("bucket")
        .annotate(**SUMS)
        .order_by("bucket")
    )
    return [_finish(dict(r)) for r in rows]


def top_keys(kind: str, range_key: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = _rows(kind, range_key).values("key").annotate(**SUMS).order_by("-s_count", "key")[:limit]
    return [_finish(dict(r)) for r in rows]


def tmdb_summary(range_key: str) -> dict[str, int]:
    """Split TMDB API-token calls from image CDN fetches across the selected window."""
    agg = _rows("tmdb", range_key).aggregate(
        api_calls=Sum("count", filter=~Q(key="image")),
        image_calls=Sum("count", filter=Q(key="image")),
        errors=Sum("errors"),
        status_4xx=Sum("status_4xx"),
        status_429=Sum("status_429"),
        retries=Sum("retries"),
    )
    return {k: int(v or 0) for k, v in agg.items()}


def tmdb_by_source(range_key: str, limit: int = 20) -> list[dict[str, Any]]:
    """TMDB usage grouped by caller/source tag (stored in MetricRollup.method)."""
    rows = (
        _rows("tmdb", range_key)
        .values("method")
        .annotate(
            **SUMS,
            api_calls=Sum("count", filter=~Q(key="image")),
            image_calls=Sum("count", filter=Q(key="image")),
        )
        .order_by("-s_count", "method")[:limit]
    )
    out = []
    for r in rows:
        item = _finish(dict(r))
        item["source"] = item.pop("method") or "unspecified"
        item["api_calls"] = int(item.get("api_calls") or 0)
        item["image_calls"] = int(item.get("image_calls") or 0)
        out.append(item)
    return out


def tmdb_daily(range_key: str) -> list[dict[str, Any]]:
    """Daily UTC breakdown of TMDB API token calls vs CDN image fetches."""
    rows = (
        _rows("tmdb", range_key)
        .annotate(day=TruncDate("minute", tzinfo=UTC))
        .values("day")
        .annotate(
            api_calls=Sum("count", filter=~Q(key="image")),
            image_calls=Sum("count", filter=Q(key="image")),
            errors=Sum("errors"),
            status_4xx=Sum("status_4xx"),
            status_429=Sum("status_429"),
        )
        .order_by("-day")
    )
    return [
        {
            "day": r["day"],
            "api_calls": int(r["api_calls"] or 0),
            "image_calls": int(r["image_calls"] or 0),
            "errors": int(r["errors"] or 0),
            "status_4xx": int(r["status_4xx"] or 0),
            "status_429": int(r["status_429"] or 0),
        }
        for r in rows
    ]


def _link(name: str, query: str = "") -> str:
    try:
        return reverse(name) + query
    except NoReverseMatch:
        return ""


def _card(card_id: str, label: str, value: Any, status: str, **extra: Any) -> dict[str, Any]:
    return {"id": card_id, "label": label, "value": value, "status": status, **extra}


def cards() -> list[dict[str, Any]]:
    from procrastinate.contrib.django.models import ProcrastinateJob

    from thelist.catalog.budget import TokenBucket
    from thelist.catalog.models import Movie
    from thelist.core.tasks import HEARTBEAT_KEY
    from thelist.lists.models import Report

    now = timezone.now()
    out = []

    try:
        raw_beat = cache.get(HEARTBEAT_KEY)
    except Exception:
        beat_value: str | None = "unknown"
        age = None
    else:
        beat = parse_datetime(raw_beat or "")
        age = now - beat if beat else None
        beat_value = f"{int(age.total_seconds() // 60)} min ago" if age is not None else "never"
    out.append(
        _card(
            "heartbeat",
            "Worker heartbeat",
            beat_value,
            "ok" if age is not None and age <= HEARTBEAT_MAX_AGE else "bad",
        )
    )

    try:
        headroom: float | None = TokenBucket().headroom()
    except Exception:
        headroom = None
    out.append(
        _card(
            "tmdb",
            "TMDB token headroom",
            "unknown" if headroom is None else int(headroom),
            "warn" if not headroom else "ok",
        )
    )

    api_24h = tmdb_summary("24h")["api_calls"]
    out.append(
        _card(
            "tmdb-usage",
            "TMDB API calls (24 h)",
            api_24h,
            "warn" if api_24h >= 1000 else "ok",
            link=_link("admin:dashboard_tmdb"),
        )
    )

    days = int(get_setting("catalog.refresh_interval_days"))
    backlog = Movie.objects.filter(
        Q(last_synced_at__lt=now - timedelta(days=days)) | Q(last_synced_at__isnull=True)
    ).count()
    out.append(_card("backlog", "Refresh backlog", backlog, "ok" if backlog == 0 else "warn"))

    failed = (
        ProcrastinateJob.objects.filter(
            status="failed",
            procrastinateevent__type="failed",
            procrastinateevent__at__gte=now - timedelta(hours=24),
        )
        .distinct()
        .count()
    )
    out.append(
        _card(
            "jobs",
            "Failed jobs (24 h)",
            failed,
            "ok" if failed == 0 else "bad",
            link=_link("admin:procrastinate_procrastinatejob_changelist", "?status=failed"),
        )
    )

    flagged = Movie.objects.filter(tmdb_missing=True).count()
    out.append(
        _card(
            "flagged",
            "Movies missing on TMDB",
            flagged,
            "ok" if flagged == 0 else "warn",
            link=_link("admin:catalog_movie_changelist", "?tmdb_missing__exact=1"),
        )
    )

    reports = Report.objects.filter(resolved_at__isnull=True).count()
    out.append(
        _card(
            "reports",
            "Open reports",
            reports,
            "ok" if reports == 0 else "warn",
            link=_link("admin:lists_report_changelist"),
        )
    )

    last = BackupRun.last_success()
    failure = BackupRun.objects.filter(status=BackupRun.Status.FAILED)
    if last is not None and last.finished_at is not None:
        failure = failure.filter(started_at__gt=last.finished_at)
    newest_failure = failure.order_by("-started_at").first()
    fresh = last is not None and last.finished_at and now - last.finished_at <= BACKUP_MAX_AGE
    out.append(
        _card(
            "backup",
            "Last successful backup",
            f"{last.finished_at:%Y-%m-%d %H:%M} UTC" if last and last.finished_at else "never",
            "ok" if fresh else "bad",
            detail=newest_failure.message[-300:] if newest_failure else "",
        )
    )
    return out


def _range(request: HttpRequest) -> str:
    value = request.GET.get("range", "24h")
    return value if value in RANGES else "24h"


def _charts(kind: str, range_key: str) -> list[dict[str, Any]]:
    buckets = bucketed(kind, range_key)
    minutes = RANGES[range_key][1].total_seconds() / 60
    t = [b["bucket"] for b in buckets]

    def chart(title: str, name: str, values: list[float], unit: str = "") -> dict[str, Any]:
        svg = line_chart_svg({name: list(zip(t, values, strict=True))}, unit=unit, title=title)
        # Built and XML-escaped by charts.line_chart_svg.
        return {"title": title, "svg": mark_safe(svg)}  # noqa: S308  # nosec B308 B703

    out = [
        chart("Requests per minute", "per minute", [b["count"] / minutes for b in buckets]),
        chart("Error rate", "errors %", [b["error_pct"] for b in buckets], "%"),
        chart("p95 latency", "p95", [b["p95"] for b in buckets], "ms"),
    ]
    if kind == "tmdb":
        out.append(chart("HTTP 429 responses", "429", [b["status_429"] for b in buckets]))
        out.append(chart("Retries", "retries", [b["retries"] for b in buckets]))
    return out


def _context(site: Any, request: HttpRequest, title: str) -> dict[str, Any]:
    return {**site.each_context(request), "title": title}


def index_view(site: Any, request: HttpRequest) -> HttpResponse:
    context = {**_context(site, request, "Dashboard"), "cards": cards()}
    return TemplateResponse(request, "admin/dashboard/index.html", context)


def metrics_view(site: Any, request: HttpRequest, kind: str) -> HttpResponse:
    range_key = _range(request)
    title = "Requests" if kind == "request" else "TMDB"
    context = {
        **_context(site, request, f"{title} dashboard"),
        "kind": kind,
        "range": range_key,
        "ranges": list(RANGES),
        "charts": _charts(kind, range_key),
        "top": top_keys(kind, range_key),
    }
    if kind == "tmdb":
        context["tmdb_summary"] = tmdb_summary(range_key)
        context["tmdb_by_source"] = tmdb_by_source(range_key)
        context["tmdb_daily"] = tmdb_daily(range_key)
    page = "requests" if kind == "request" else "tmdb"
    return TemplateResponse(request, f"admin/dashboard/{page}.html", context)
