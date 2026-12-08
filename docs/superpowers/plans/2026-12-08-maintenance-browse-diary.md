# Procrastinate Logs, Browse Rate Limit, Diary Pagination Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Three independent fixes: quieter procrastinate start-up logs (with a guard test), a dedicated rate limit for `/lists/browse/`, and a paginated diary with stats computed in the database.

**Architecture:** Settings-only change for logs; the existing `@ratelimit` decorator plus a new `ratelimit.browse` site setting; `diary` rewritten around a `Paginator` and DB aggregates.

**Tech Stack:** Django 6.1, procrastinate 3.12, Django templates.

**Spec:** `docs/superpowers/specs/2026-12-08-maintenance-browse-diary-design.md`

## Global Constraints

- `"ratelimit.browse": "60/m"`; a new `ratelimit.*` key needs a `core` migration.
- `DIARY_PER_PAGE = 50`; page links keep `?year=`; undated entries appear on the last page only.
- Diary keeps `Cache-Control: private, no-store` and `noindex`.
- `access.can_view` decides `list_accessible`, for the shown page only.

## Review Focus

1. `?page=` out of range, or not a number: the page is still 200 (Django `get_page` clamps). Pinned in Task 3 (`test_diary_bad_page_param`).
2. A year with zero dated entries but undated ones: undated still show. Pinned in Task 3 (`test_diary_only_undated`).
3. `?year=` combined with `?page=2`: the stats are for the year, the entries are from page 2 of that year. Pinned in Task 3 (`test_diary_paginates_50`).
4. The rate limit also applies to htmx browse requests and answers 429, which htmx swaps. Pinned in Task 2 (`test_browse_rate_limited`).
5. A logger change that swallows job errors: only `procrastinate.periodic` and `procrastinate.blueprints` change. Pinned in Task 1 (`test_only_startup_loggers_quieted`).

---

### Task 1: Procrastinate registration guard and log noise

**Files:** Modify `src/thelist/settings.py` (`LOGGING["loggers"]`). Test `tests/test_procrastinate_registry.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_periodic_tasks_registered_once`: the `Counter` of `t.task.name` over `procrastinate_app.periodic_registry.periodic_tasks.values()` has every count == 1, and the names include `catalog.sync_mdblist` and `catalog.refresh_stale`.
  - `test_only_startup_loggers_quieted`: `settings.LOGGING["loggers"]["procrastinate.periodic"]["level"] == "WARNING"` and the same for `procrastinate.blueprints`. The keys `procrastinate`, `procrastinate.worker` and `procrastinate.jobs` are absent.
- [ ] **Step 2: Run.** Expected: the first test passes (a guard), the second fails.
- [ ] **Step 3: Implement.** Add the two loggers at WARNING.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `chore: quiet procrastinate start-up logs; guard single task registration`.

### Task 2: Rate limit on browse

**Files:** Modify `src/thelist/lists/diary_views.py` (`browse`) and `src/thelist/core/site_settings.py`, plus a new core migration. Test `tests/lists/test_browse_ratelimit.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_browse_rate_limited`: set `SiteSetting ratelimit.browse = "2/m"` and clear the cache. Two GETs to `reverse("lists:browse")` give 200, and the third gives 429. The same holds with header `HX-Request: true`.
  - `test_browse_limit_setting_exists`: `"ratelimit.browse" in site_settings.RATE_KEYS` and `DEFAULTS["ratelimit.browse"] == "60/m"`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Add `@ratelimit("browse", "ratelimit.browse")` under `@require_GET`, add the default, and run `makemigrations core -n browse_ratelimit`.
- [ ] **Step 4: Run** `pytest tests/lists tests/core -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(lists): rate limit browse`.

### Task 3: Diary pagination with DB stats

**Files:** Modify `src/thelist/lists/diary_views.py` (`diary`, `DIARY_PER_PAGE = 50`) and `src/thelist/lists/templates/lists/diary.html` (page links, the same markup pattern as `browse.html` lines 62–75). Test `tests/lists/test_diary_pagination.py`.

**Interfaces:** the context keys stay `years`, `selected_year`, `dated_entries`, `undated_entries`, `total_watches`, `unique_movie_count`, `total_runtime_label` and `checklist_count`. `page_obj` and `page_qs` (the query string without `page`) are added.

- [ ] **Step 1: Write the failing tests** (a helper creates N `WatchedItem`s with distinct `watched_on` dates for one user via `make_list` and a `WatchSession`):
  - `test_diary_paginates_50`: 120 dated entries in 2026. Page 1 shows the newest 50, and `?page=3` shows 20. With `?year=2026&page=2`, the response contains `year=2026&amp;page=3` (or `page=1`) in its links.
  - `test_diary_stats_cover_whole_year_not_page`: 120 entries give `total_watches == 120` on page 2. `total_runtime_label` reflects all 120.
  - `test_diary_undated_only_on_last_page`: 60 dated and 3 undated entries. Page 1 lacks the undated heading "Checked off without a watch date"; page 2 has it.
  - `test_diary_only_undated`: 0 dated and 2 undated entries. The page shows both, and the stats read 2.
  - `test_diary_bad_page_param`: `?page=abc` and `?page=999` both give 200.
  - `test_diary_query_count_bounded`: the number of captured queries for 5 entries equals the number for 120 (filter out session and site-settings queries per AGENTS.md).
- [ ] **Step 2: Run.** Expected: FAIL (no pagination, and the query count grows).
- [ ] **Step 3: Implement.**
  - Base queryset `WatchedItem.objects.filter(session__user=user, movie__is_adult=False)`.
  - `years` comes from `base.filter(watched_on__isnull=False).dates("watched_on", "year", order="DESC")`.
  - The year filter applies `watched_on__year`.
  - Stats come from one `.aggregate(total=Count("pk"), unique=Count("movie", distinct=True), minutes=Sum("movie__runtime"))`.
  - Dated entries are paginated with `select_related` as today. Undated entries are added when `page_obj.number == paginator.num_pages`, or when there are no dated entries.
  - `list_accessible` is set on the page's entries plus the undated entries shown.
- [ ] **Step 4: Run** `pytest tests/lists -q`. Expected: PASS, including the existing diary tests in `test_share_link_secrecy.py` and `test_enhancements.py`.
- [ ] **Step 5: Commit** `feat(lists): paginate the diary; stats from the database`.
