"""CSV / Markdown list export and CSV / Letterboxd / IMDb background bulk import."""

import csv
import io
import re
from datetime import timedelta
from typing import Any, cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from thelist.accounts.models import User
from thelist.catalog import tmdb
from thelist.catalog.importer import AdultTitleRejected, import_movie
from thelist.catalog.models import Movie
from thelist.core.params import parse_tmdb_id
from thelist.core.ratelimit import ratelimit
from thelist.lists import access, item_views, view_modes
from thelist.lists.models import ListImport, MovieList
from thelist.lists.tasks import queue_import, queue_og

MAX_IMPORT_BYTES = 512 * 1024  # 512 KB
MAX_IMPORT_ROWS = 100
MAX_LOG_ERRORS = 25
# Imports a user may have waiting or running at once (each costs up to ~2 TMDB calls a row,
# from the budget interactive search shares). Older ones are stuck: fail_stale_imports.
MAX_ACTIVE_IMPORTS = 2
IMPORT_STALE_AFTER = timedelta(hours=1)
STALE_IMPORT_ERROR = "The import stopped before it finished. Please try again."
_IMDB_RE = re.compile(r"\b(tt[0-9]{6,10})\b", re.IGNORECASE)
_TMDB_PREFIX_RE = re.compile(r"^(?:tmdb[:\s#]+)?([0-9]{1,9})$", re.IGNORECASE)
_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r", "\n")


def _safe_csv_cell(value: str) -> str:
    """Neutralize spreadsheet formula injection in untrusted text cells."""
    if value and (value[0] in _FORMULA_CHARS or value.lstrip(" ")[:1] in _FORMULA_CHARS):
        return "'" + value
    return value


def render_csv(request: HttpRequest, lst: MovieList) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Position",
            "Title",
            "Year",
            "TMDB ID",
            "IMDb ID",
            "Runtime (min)",
            "Genres",
            "Note",
            "URL",
        ]
    )
    for idx, item in enumerate(access.visible_items(lst), start=1):
        movie = item.movie
        writer.writerow(
            [
                idx,
                _safe_csv_cell(movie.title),
                movie.release_date.year if movie.release_date else "",
                movie.tmdb_id,
                movie.imdb_id,
                movie.runtime or "",
                _safe_csv_cell(", ".join(movie.genres or [])),
                _safe_csv_cell(item.note),
                request.build_absolute_uri(movie.get_absolute_url()),
            ]
        )
    return buf.getvalue()


def render_markdown(request: HttpRequest, lst: MovieList) -> str:
    lines = [f"# {lst.title}", ""]
    if lst.description:
        lines.extend([lst.description.strip(), ""])
    lines.append(f"_{request.build_absolute_uri(lst.canonical_url())}_")
    lines.append("")
    for idx, item in enumerate(access.visible_items(lst), start=1):
        movie = item.movie
        year = f" ({movie.release_date.year})" if movie.release_date else ""
        rt = view_modes.format_runtime(movie.runtime)
        rt_str = f" — {rt}" if rt else ""
        url = request.build_absolute_uri(movie.get_absolute_url())
        imdb = f" · [IMDb](https://www.imdb.com/title/{movie.imdb_id}/)" if movie.imdb_id else ""
        lines.append(f"{idx}. **[{movie.title}]({url})**{year}{rt_str}{imdb}")
        if item.note:
            note_one_line = " ".join(item.note.splitlines()).strip()
            lines.append(f"   > {note_one_line}")
    lines.append("")
    return "\n".join(lines)


def _export_response(request: HttpRequest, lst: MovieList) -> HttpResponse:
    fmt = request.GET.get("format", "csv").strip().lower()
    if fmt not in ("csv", "md"):
        return HttpResponseBadRequest(_("Choose format=csv or format=md."))
    if fmt == "md":
        body = render_markdown(request, lst)
        response = HttpResponse(body, content_type="text/markdown; charset=utf-8")
        ext = "md"
    else:
        body = render_csv(request, lst)
        response = HttpResponse(body, content_type="text/csv; charset=utf-8")
        ext = "csv"
    response["Content-Disposition"] = f'attachment; filename="{lst.slug}.{ext}"'
    response["X-Content-Type-Options"] = "nosniff"
    if lst.visibility != MovieList.Visibility.PUBLIC or not access.can_have_preview(lst):
        response["X-Robots-Tag"] = "noindex, nofollow"
        patch_cache_control(response, private=True, no_store=True)
    return response


@require_GET
@ratelimit("list_export", "ratelimit.list_export")
def export_list(request: HttpRequest, slug: str, short_id: str) -> HttpResponse:
    lst = access.get_list_by_short_id(request.user, short_id)
    return _export_response(request, lst)


@require_GET
@ratelimit("list_export", "ratelimit.list_export")
def export_list_shared(request: HttpRequest, token: str) -> HttpResponse:
    lst = access.get_list_by_token(request.user, token)
    return _export_response(request, lst)


def _parse_year(raw: str | None) -> int | None:
    token = (raw or "").strip()
    if len(token) >= 4 and token[:4].isascii() and token[:4].isdigit():
        year = int(token[:4])
        if 1870 <= year <= 2100:
            return year
    return None


def _parse_csv_text(text: str) -> list[dict[str, Any]] | None:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return None
    lower_map = {name.strip().lower(): name for name in reader.fieldnames if name}
    title_col = lower_map.get("name") or lower_map.get("title")
    year_col = lower_map.get("year") or lower_map.get("release year")
    imdb_col = (
        lower_map.get("imdb id")
        or lower_map.get("imdb_id")
        or lower_map.get("const")
        or lower_map.get("imdb")
    )
    tmdb_col = lower_map.get("tmdb id") or lower_map.get("tmdb_id")
    note_col = lower_map.get("note") or lower_map.get("description") or lower_map.get("review")
    if not (title_col or imdb_col or tmdb_col):
        return None

    entries: list[dict[str, Any]] = []
    for row in reader:
        if len(entries) >= MAX_IMPORT_ROWS:
            break
        entry: dict[str, Any] = {}
        if tmdb_col and row.get(tmdb_col):
            tmdb_id = parse_tmdb_id(row[tmdb_col].strip())
            if tmdb_id:
                entry["tmdb_id"] = tmdb_id
        if imdb_col and row.get(imdb_col):
            m = _IMDB_RE.search(row[imdb_col])
            if m:
                entry["imdb_id"] = m.group(1).lower()
        if title_col and row.get(title_col):
            title = row[title_col].strip()[:200]
            if title:
                entry["title"] = title
        if year_col and row.get(year_col):
            yr = _parse_year(row[year_col])
            if yr:
                entry["year"] = yr
        if note_col and row.get(note_col):
            entry["note"] = row[note_col].strip()[:500]
        if entry.get("tmdb_id") or entry.get("imdb_id") or entry.get("title"):
            entries.append(entry)
    return entries


def _split_title_year(line: str) -> tuple[str, int | None] | None:
    """Parse ``Title (YYYY)`` in O(1) without polynomial regex backtracking."""
    if len(line) < 7 or not line.endswith(")") or line[-6] != "(":
        return None
    year_str = line[-5:-1]
    if not (year_str.isascii() and year_str.isdigit()):
        return None
    title = line[:-6].strip()
    if not title:
        return None
    return title[:200], _parse_year(year_str)


def _parse_lines_text(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for raw_line in text.replace("\x00", "").splitlines():
        if len(entries) >= MAX_IMPORT_ROWS:
            break
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m_imdb = _IMDB_RE.search(line)
        if m_imdb:
            entries.append({"imdb_id": m_imdb.group(1).lower()})
            continue
        m_tmdb = _TMDB_PREFIX_RE.fullmatch(line)
        if m_tmdb and int(m_tmdb.group(1)) > 0:
            entries.append({"tmdb_id": int(m_tmdb.group(1))})
            continue
        title_year = _split_title_year(line)
        if title_year is not None:
            title, yr = title_year
            entries.append({"title": title, **({"year": yr} if yr else {})})
            continue
        entries.append({"title": line[:200]})
    return entries


class CsvUnreadable(ValueError):
    """The CSV can't be parsed (a field over the csv module's limit, a stray quote...)."""


def parse_import_payload(csv_text: str = "", lines_text: str = "") -> list[dict[str, Any]]:
    """Parse Letterboxd/IMDb CSV and/or plain-text lines into normalized import entries."""
    entries: list[dict[str, Any]] = []
    if csv_text.strip():
        try:
            parsed_csv = _parse_csv_text(csv_text)
        except csv.Error as e:
            raise CsvUnreadable(str(e)) from e
        entries.extend(parsed_csv if parsed_csv is not None else _parse_lines_text(csv_text))
    if lines_text.strip() and len(entries) < MAX_IMPORT_ROWS:
        entries.extend(_parse_lines_text(lines_text)[: MAX_IMPORT_ROWS - len(entries)])
    return entries[:MAX_IMPORT_ROWS]


def _resolve_entry_tmdb_id(entry: dict[str, Any], client: tmdb.TmdbClient) -> int | None:
    if entry.get("tmdb_id"):
        return int(entry["tmdb_id"])
    imdb_id = entry.get("imdb_id")
    if imdb_id:
        cached = Movie.objects.visible().filter(imdb_id=imdb_id).first()
        if cached is not None:
            return cached.tmdb_id
        found = client.find_by_imdb_id(imdb_id)
        if found is not None:
            return found
    title = (entry.get("title") or "").strip()
    if not title:
        return None
    year = entry.get("year")
    data = client.search_movies(title)
    results = [r for r in data.get("results") or [] if not r.get("adult") and r.get("id")]
    if not results:
        return None
    if year:
        exact_year = [r for r in results if (r.get("release_date") or "").startswith(str(year))]
        if exact_year:
            return int(exact_year[0]["id"])
    return int(results[0]["id"])


def process_import_job(job_id: int, *, client: tmdb.TmdbClient | None = None) -> None:
    """Resolve and add each entry in a ListImport job to its MovieList."""
    # Only a waiting job starts. One already failed (by fail_stale_imports, which can't
    # take the job off the queue) or finished stays as it is.
    started = ListImport.objects.filter(pk=job_id, status=ListImport.Status.QUEUED).update(
        status=ListImport.Status.RUNNING
    )
    job = ListImport.objects.select_related("list").filter(pk=job_id).first() if started else None
    if job is None:
        return

    api = client or tmdb.get_client(interactive=False, source="bulk_import")
    added = skipped = failed = 0
    errors: list[str] = []
    lst = job.list

    try:
        for entry in job.entries or []:
            label = entry.get("title") or entry.get("imdb_id") or str(entry.get("tmdb_id", "?"))
            try:
                tmdb_id = _resolve_entry_tmdb_id(entry, api)
                if tmdb_id is None:
                    failed += 1
                    if len(errors) < MAX_LOG_ERRORS:
                        errors.append(f"Not found: {label}")
                    continue
                movie = import_movie(tmdb_id, client=api)
                item = item_views.add_movie(lst, movie)
                note = (entry.get("note") or "").strip()[:500]
                if note:
                    item.note = note
                    item.save(update_fields=["note"])
                added += 1
            except item_views.AlreadyInList:
                skipped += 1
            except item_views.ListFull:
                failed += 1
                if len(errors) < MAX_LOG_ERRORS:
                    errors.append("List reached its maximum number of movies.")
                break
            except AdultTitleRejected, tmdb.TmdbNotFound:
                failed += 1
                if len(errors) < MAX_LOG_ERRORS:
                    errors.append(f"Skipped unavailable title: {label}")
            except tmdb.TmdbError:
                failed += 1
                if len(errors) < MAX_LOG_ERRORS:
                    errors.append(f"TMDB error while looking up: {label}")
        if added:
            queue_og(lst)
        job.status = ListImport.Status.DONE
    except Exception:
        job.status = ListImport.Status.FAILED
        raise
    finally:
        job.added_count = added
        job.skipped_count = skipped
        job.failed_count = failed
        job.errors = errors
        job.finished_at = timezone.now()
        job.save(
            update_fields=[
                "status",
                "added_count",
                "skipped_count",
                "failed_count",
                "errors",
                "finished_at",
            ]
        )


def active_imports(user: User) -> int:
    """The user's imports that are waiting or running, and not yet stale."""
    return ListImport.objects.filter(
        user=user,
        status__in=(ListImport.Status.QUEUED, ListImport.Status.RUNNING),
        created_at__gte=timezone.now() - IMPORT_STALE_AFTER,
    ).count()


def _import_error(
    request: HttpRequest, lst: MovieList, message: str, status: int = 200
) -> HttpResponse:
    # htmx swaps only 2xx and 429 responses (base.html), so errors use one of those.
    if request.headers.get("HX-Request"):
        context = {"list": lst, "error": message}
        return render(request, "lists/_import_status.html", context, status=status)
    messages.error(request, message)
    return HttpResponseRedirect(lst.get_absolute_url() + "edit/")


@login_required
@require_POST
@ratelimit("import", "ratelimit.import")
def start_import(request: HttpRequest, short_id: str) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    csv_text = ""
    uploaded = request.FILES.get("csv_file")
    if uploaded is not None:
        if uploaded.size is not None and uploaded.size > MAX_IMPORT_BYTES:
            return _import_error(request, lst, _("CSV file must be 512 KB or smaller."))
        raw = uploaded.read(MAX_IMPORT_BYTES + 1)
        if len(raw) > MAX_IMPORT_BYTES:
            return _import_error(request, lst, _("CSV file must be 512 KB or smaller."))
        try:
            csv_text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return _import_error(request, lst, _("Upload a UTF-8 CSV file."))
    lines_text = request.POST.get("raw_lines", "").replace("\x00", "")[:64_000]
    try:
        entries = parse_import_payload(csv_text, lines_text)
    except CsvUnreadable:
        return _import_error(
            request,
            lst,
            _("Couldn't read that CSV file: a field is too long, or the file is malformed."),
        )
    if not entries:
        return _import_error(
            request,
            lst,
            _("No movies found to import. Upload a CSV or paste IMDb IDs / titles."),
        )
    with transaction.atomic():
        # Hold the user's row while counting, so two uploads at once can't both pass the cap.
        User.objects.select_for_update().filter(pk=cast(User, request.user).pk).first()
        if active_imports(cast(User, request.user)) >= MAX_ACTIVE_IMPORTS:
            return _import_error(
                request,
                lst,
                _("You are already importing into your lists. Try again when that has finished."),
                status=429,
            )
        job = ListImport.objects.create(
            list=lst,
            user=cast(User, request.user),
            status=ListImport.Status.QUEUED,
            total_rows=len(entries),
            entries=entries,
        )
        queue_import(job.pk)

    if not request.headers.get("HX-Request"):
        messages.success(
            request,
            _("Import started for %(n)d entries. Refresh shortly to see newly added movies.")
            % {"n": len(entries)},
        )
        return HttpResponseRedirect(lst.get_absolute_url() + "edit/")
    return render(request, "lists/_import_status.html", {"list": lst, "job": job})


@login_required
@require_GET
@never_cache
@ratelimit("poll", "ratelimit.poll", quiet=True)
def import_status(request: HttpRequest, short_id: str, job_id: int) -> HttpResponse:
    lst = access.get_owned_list(request.user, short_id)
    job = get_object_or_404(ListImport, pk=job_id, list=lst, user=cast(User, request.user))
    return render(request, "lists/_import_status.html", {"list": lst, "job": job})
