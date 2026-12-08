# Procrastinate log noise, browse rate limit, diary pagination — short design

**Status:** approved in conversation 2026-12-08. **Size:** small changes.

## 1. Procrastinate "duplicate registration"

- **Finding:** nothing is registered twice. `app.periodic_registry` holds 11 periodic
  tasks, one per name. Procrastinate 3.12 logs "Registering task …" once when the
  blueprint task is defined and again when `contrib.django` copies the blueprint into
  the app (`add_tasks_from`). The second "Adding tasks from blueprint" line is the
  builtin tasks.
- **Change:** a regression test asserting every periodic task name is registered exactly
  once and has the expected cron. Set the `procrastinate.periodic` and
  `procrastinate.blueprints` loggers to WARNING in `LOGGING`, so worker start-up logs
  stop repeating them. Job, worker and error logs stay at the root level.
- **Approaches:** silence the loggers (chosen), or leave it as is: the log is misleading,
  and it already sent us looking for a bug.

## 3. Rate limit on `/lists/browse/`

- **Why:** anonymous, uncached, and a heavy query (full-text `icontains` across title,
  description and owner name, an `Exists` genre filter, and card annotations). Today it
  has no rate limit at all.
- **Change:** `@ratelimit("browse", "ratelimit.browse")` on `diary_views.browse`, with
  `"ratelimit.browse": "60/m"` added to `DEFAULTS` and a `core` migration for the
  `SiteSetting.key` choices. Over the limit, the existing decorator answers 429, which
  htmx swaps.
- **Approaches:** a dedicated group (chosen; AGENTS.md: expensive endpoints get their own
  group), or reuse `search` (30/m), which would couple two unrelated budgets.

## 4. Diary pagination

- **Why:** `diary` loads every `WatchedItem` for the user and computes stats in Python, so
  the page grows without bound.
- **Change:**
  - Stats come from database aggregates over the selected year, or all time when no year
    is chosen: total watches `Count`, unique movies `Count(distinct)`, and runtime `Sum`.
    The year list comes from `.dates("watched_on", "year")`.
  - Dated entries are paginated at `DIARY_PER_PAGE = 50`, newest first, with page links
    styled like `browse`. The links keep `?year=`.
  - Undated entries show only on the last page.
  - `list_accessible` is computed for the current page's entries only.
- **Approaches:** page links (chosen; matches `browse`, bookmarkable, no JS), or an htmx
  "load more" (more state, weaker for screen readers and the back button).
- **Unchanged:** `Cache-Control: private, no-store` and `noindex`, as today.

## Tests (RED first)

- `test_periodic_tasks_registered_once`
- `test_browse_rate_limited` (429 past the limit; a new setting key exists)
- `test_diary_paginates_50` (page 2 holds entry 51; the page links keep `year`)
- `test_diary_stats_cover_whole_year_not_page`
- `test_diary_query_count_bounded` (queries for 5 entries == queries for 120)
