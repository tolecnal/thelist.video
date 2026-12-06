# thelist.movie Phase 3: TMDB Catalog Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Signed-in people can search TMDB and open a movie page. Movies and posters are cached locally and refreshed on a schedule. Every TMDB call goes through one budgeted, measured client.

**Architecture:**
- A new `thelist.catalog` app owns:
  - Movie and Poster;
  - the TMDB client (`tmdb.py`) with its Valkey token bucket and circuit breaker;
  - search, import and refresh services;
  - the poster image pipeline;
  - Procrastinate tasks.
- `thelist.core` gains two things later phases reuse:
  - `SiteSetting`, for admin-tunable values;
  - a Valkey rate limiter for our own endpoints.
- Web requests touch TMDB only for an explicit search or import. Everything else (poster downloads, refreshes) runs in the worker.

**Tech Stack:** Phase 1–2 stack plus httpx 0.29 (TMDB HTTP) and Pillow 13 (AVIF/WebP/JPEG; the cp315 musllinux wheel exists). Tests mock HTTP with `httpx.MockTransport`, so no extra test dependency.

**Spec:** `docs/superpowers/specs/2026-12-06-thelist-movie-design.md` (§9 Movie/Poster/SiteSetting, §10, §11 rate limiting for search, §13 TMDB call records, §16 search and movie page, §5 TMDB attribution)

**Builds on:** branch `phase2-accounts` (MR !2). This branch, `phase3-catalog`, is cut from it. Retarget to `main` after !2 merges.

## Global Constraints

- **Single client.** Only `thelist.catalog.tmdb` talks to `api.themoviedb.org` or `image.tmdb.org`; no other module imports httpx.
- **Auth and identity.**
  - Auth: `Authorization: Bearer <TMDB_READ_TOKEN>` (env, `*_FILE` supported, required when not DEBUG).
  - `User-Agent: thelist.movie/<version> (+https://thelist.movie/about/)`.
- **Global budget.** A token bucket in Valkey, default **20 req/s** (`SiteSetting` `tmdb.requests_per_second`).
  - Honour `429` + `Retry-After`.
  - Exponential backoff with jitter on 5xx and timeouts, max 3 attempts.
  - Circuit breaker opens after 5 consecutive 5xx/timeouts, for 60 s.
- **Request shape.**
  - Movie fetch: one request with `append_to_response=images,release_dates,external_ids&include_image_language=en,null`.
  - `include_adult=false` on every search.
- **Adult titles.**
  - Adult titles are never stored on add (rejected).
  - A refresh that flips `adult` hides the movie everywhere (`Movie.objects.visible()`).
- **Search cache.** Results are cached in Valkey for **24 h**, keyed by normalised query + page.
- **Call records.** Every TMDB call records endpoint template, status, latency, bytes and retries (`TmdbCall`).
- **No hot-linking.** Pages never reference `image.tmdb.org`: posters are served only from local media.
  - Search results show a local poster when the movie is cached, else a placeholder.
- **Refresh.**
  - `/movie/changes` (max **14-day** window) refetches changed cached movies.
  - Movies older than the interval (default **7 days**, `catalog.refresh_interval_days`) are refetched spread over time.
  - A TMDB 404 flags the movie (`tmdb_missing`) and never deletes it.
  - Posters are never deleted, only marked `tmdb_removed`.
- **Images.**
  - Download the original once.
  - Generate widths **185 / 342 / 500 / 780** (never upscale) in **AVIF, WebP and JPEG**.
  - Use content-hashed filenames under `posters/`, through Django storage (`default_storage`).
  - Serve via Caddy with long cache headers (already set for `/media/*`).
- **Own rate limits.**
  - Search is rate-limited per user and per IP. Over budget returns `429` + `Retry-After`, with a friendly HTMX message.
  - Default `ratelimit.search` = `30/m`.
- **Attribution.** About page carries "This product uses the TMDB API but is not endorsed or certified by TMDB" plus the TMDB logo.
- **Project conventions.**
  - Latest stable versions of new dependencies (`uv add`, no upper bounds); check `uv tree --outdated` before the last commit.
  - Every new library/service gets a `THIRD_PARTY` entry.
  - All UI strings translatable; templates extend `base.html`.
  - CSP stays strict: no inline scripts without nonce, no `unsafe-eval`.
  - Image stays runtime-only.

## Review Focus

1. **Valkey down.**
   - The TMDB budget cannot be checked, so the client must refuse (`TmdbBusy`) rather than call TMDB unmetered.
   - Our own rate limiter fails open.
   - The search page shows "try again" instead of a 500. Test in Task 2 and Task 5.
2. **TMDB down or slow during import.** The person sees a friendly error, and no half-written Movie row or orphan Poster rows remain. Test in Task 4.
3. **Double-click import / concurrent import of the same `tmdb_id`.** Exactly one Movie and no `IntegrityError` 500. Test in Task 4.
4. **Hostile or odd search input.**
   - `"  Alien "` and `"alien"` share one cache entry.
   - Queries under 2 characters never reach TMDB.
   - Queries over 100 characters are truncated.
   - Non-Latin text works. Test in Task 5.
5. **Bad image bytes.** A non-image, truncated file or decompression bomb marks the poster `failed` without crashing the worker. A later retry is possible. Test in Task 6.

---

## File Structure

```
src/thelist/core/
  models.py              # SiteSetting
  site_settings.py       # DEFAULTS, get_setting(), parse_rate()
  ratelimit.py           # client_ip(), ratelimit() decorator, RateLimited
  admin.py               # SiteSetting admin (validated against DEFAULTS types)
src/thelist/catalog/
  __init__.py, apps.py, admin.py, urls.py, views.py
  models.py              # Movie (+ MovieQuerySet.visible), Poster, TmdbCall, SyncCursor
  budget.py              # TokenBucket (Valkey Lua), CircuitBreaker
  tmdb.py                # TmdbClient, TmdbError/TmdbBusy/TmdbUnavailable/TmdbNotFound, get_client()
  search.py              # normalise_query(), search_movies()
  importer.py            # import_movie(), apply_details(), AdultTitleRejected
  images.py              # POSTER_WIDTHS, FORMATS, render_poster()
  tasks.py               # download_poster, refresh_movie, check_changes, refresh_stale, prune_tmdb_calls
  templatetags/posters.py  # {% poster_picture %}
  templates/catalog/{search.html, _results.html, _rate_limited.html, movie.html, _poster.html}
  static/img/tmdb-logo.svg
tests/catalog/
  conftest.py            # tmdb_mock fixture (MockTransport router), sample payloads
  test_models.py, test_budget.py, test_tmdb.py, test_import.py,
  test_search.py, test_images.py, test_refresh.py, test_pages.py
tests/core/test_site_settings.py, tests/core/test_ratelimit.py
```

---

### Task 1: Catalog models and SiteSetting

**Files:**
- Create: `src/thelist/core/site_settings.py`, `src/thelist/core/admin.py`, `src/thelist/catalog/{__init__,apps,models,admin}.py`, migrations
- Modify: `src/thelist/core/models.py`, `src/thelist/settings.py` (INSTALLED_APPS, `TMDB_READ_TOKEN`)
- Test: `tests/core/test_site_settings.py`, `tests/catalog/test_models.py`

**Interfaces:**
- Produces:
  - `SiteSetting(key: CharField pk, value: JSONField, updated_at)`.
  - `DEFAULTS: dict[str, int | str]`:
    - `tmdb.requests_per_second`: 20
    - `catalog.refresh_interval_days`: 7
    - `ratelimit.search`: "30/m"
  - `get_setting(key: str) -> Any`: DB value else default. Cached in Valkey for 60 s; the cache entry is cleared on save. Unknown key raises `KeyError`.
  - `parse_rate("30/m") -> tuple[int, int]` returns `(30, 60)`. Units are s/m/h. Anything else raises `ValueError`.
  - `Movie` fields:
    - `tmdb_id` (unique), `title`, `original_title`, `release_date` (null), `overview`, `runtime` (null), `genres` (JSON list of names), `tagline`, `imdb_id`, `raw` (JSON);
    - `is_adult`, `tmdb_missing`, `last_synced_at`, `tmdb_changed_at` (null);
    - `default_poster` (FK Poster, null, SET_NULL), `slug` (from title).
    - `Movie.objects.visible()` excludes `is_adult=True`.
  - `Poster` fields:
    - `movie` (FK), `file_path` (unique per movie), `language`, `width`, `height`, `vote_average`, `tmdb_removed`;
    - `status` ∈ `pending | ready | failed`;
    - `files` (JSON `{fmt: {width: storage_name}}`), `error`, `attempts`.
  - `TmdbCall(endpoint, status (0 = network error), latency_ms, bytes, retries, created_at indexed)`.
  - `SyncCursor(name pk, value: DateTimeField)`.
  - `settings.TMDB_READ_TOKEN`.

- [ ] **Step 1: Write the failing tests**
  - `test_get_setting_default`.
  - `test_get_setting_db_overrides_default`.
  - `test_get_setting_unknown_key_raises`.
  - `test_save_invalidates_cache`: change value, then `get_setting` returns the new value immediately.
  - `test_parse_rate` (`"30/m"` → `(30, 60)`, `"5/s"` → `(5, 1)`; `"x"` raises).
  - `test_admin_rejects_wrong_type`: `SiteSetting` admin form with `tmdb.requests_per_second = "fast"` is invalid.
  - `test_visible_excludes_adult`.
  - `test_poster_file_path_unique_per_movie`.
  - `test_tmdb_token_required_in_production`: `load_settings` without `TMDB_READ_TOKEN` and not DEBUG exits non-zero mentioning `TMDB_READ_TOKEN`.
- [ ] **Step 2:** `uv run pytest -q tests/core/test_site_settings.py tests/catalog/test_models.py`. Expected: FAIL (modules missing).
- [ ] **Step 3: Implement.**
  - Add the models and migrations, and `catalog` to INSTALLED_APPS.
  - `TMDB_READ_TOKEN` via `env_secret`. Required unless DEBUG, the same pattern as `FIELD_ENCRYPTION_KEYS`.
  - Add a dummy `TMDB_READ_TOKEN` to the Dockerfile `collectstatic` env, pytest-env and CI variables.
  - Admin:
    - `MovieAdmin` with filters `tmdb_missing`, `is_adult`, and search on title / `tmdb_id`.
    - `SiteSettingAdmin`, whose form coerces and validates `value` against `type(DEFAULTS[key])`. Keys are limited to `DEFAULTS`.
- [ ] **Step 4:** Same command. Expected: PASS. Then `uv run pytest -q`: all pass.
- [ ] **Step 5:** `git commit -m "feat: catalog models and admin-tunable site settings"`

### Task 2: TMDB budget: token bucket and circuit breaker

**Files:**
- Create: `src/thelist/catalog/budget.py`
- Test: `tests/catalog/test_budget.py`

**Interfaces:**
- Consumes: `get_setting("tmdb.requests_per_second")`.
- Produces:
  - `TokenBucket(name="tmdb")`.
    - `.acquire(max_wait: float, *, sleep=time.sleep, now=time.monotonic) -> None` raises `BudgetExhausted` after `max_wait`.
    - `.headroom() -> float`: tokens left, for admin dashboards in Phase 5.
  - `CircuitBreaker(name="tmdb", threshold=5, cooldown=60)`.
    - `.check()` raises `CircuitOpen` while open.
    - `.record_success()`.
    - `.record_failure()`.
  - Both raise `BudgetUnavailable` when Valkey errors (fail closed).
  - Refill and take run atomically in one Lua script (the Valkey connection from Django's RedisCache, `cache._cache.get_client(write=True)`).

- [ ] **Step 1: Write the failing tests** (they run against the real test Valkey):
  - `test_bucket_allows_burst_up_to_rate`: rate 5, 5 acquires with `max_wait=0` pass and the 6th raises.
  - `test_bucket_refills_over_time`.
  - `test_bucket_waits_up_to_max_wait`.
  - `test_bucket_rate_follows_site_setting`.
  - `test_breaker_opens_after_threshold`.
  - `test_breaker_closes_after_cooldown`.
  - `test_success_resets_failures`.
  - `test_valkey_down_fails_closed`: point the client at a dead port; `acquire` raises `BudgetUnavailable`. **(Review Focus 1)**
- [ ] **Step 2:** `uv run pytest -q tests/catalog/test_budget.py`. Expected: FAIL.
- [ ] **Step 3:** Implement `budget.py`.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: valkey token bucket and circuit breaker for TMDB"`

### Task 3: TMDB client

**Files:**
- Create: `src/thelist/catalog/tmdb.py`, `tests/catalog/conftest.py`
- Modify: `pyproject.toml` (`uv add httpx`)
- Test: `tests/catalog/test_tmdb.py`

**Interfaces:**
- Consumes: `TokenBucket`, `CircuitBreaker`, `TmdbCall`.
- Produces `TmdbClient(token: str, *, transport=None, bucket=None, breaker=None, sleep=time.sleep)` with:
  - `.search_movies(query: str, page: int = 1) -> dict`, calling `/3/search/movie` with `include_adult=false`.
  - `.movie(tmdb_id: int) -> dict`, with append_to_response and image language as in Global Constraints.
  - `.changed_movie_ids(start: date, end: date) -> set[int]`, calling `/3/movie/changes`. It pages through all pages, and the window must be ≤ 14 days (`ValueError`).
  - `.image(file_path: str) -> bytes`, calling `https://image.tmdb.org/t/p/original{file_path}`.

  Its exceptions all subclass `TmdbError`:
  - `TmdbNotFound` (404);
  - `TmdbBusy` (budget exhausted, or budget unavailable);
  - `TmdbUnavailable` (circuit open, or retries exhausted).

  Two more pieces:
  - `get_client(*, interactive: bool) -> TmdbClient`. Interactive (web request) uses `max_wait=1.0`, a 5 s timeout and a 2 s `Retry-After` cap. Worker uses `max_wait=30`, a 20 s timeout and a 60 s cap.
  - The fixture `tmdb_mock` is a router: `tmdb_mock.add("GET", "/3/movie/603", json=..., status=200)` records the requests it receives.

- [ ] **Step 1: Write the failing tests**
  - `test_sends_bearer_and_user_agent`.
  - `test_search_sends_include_adult_false`.
  - `test_movie_uses_single_request_with_append`: one request; its query has `append_to_response=images,release_dates,external_ids`.
  - `test_records_call`: one `TmdbCall` row, with `endpoint="/3/movie/{id}"`, status 200, bytes > 0 and retries 0.
  - `test_429_honours_retry_after`: 429 with `Retry-After: 2`, then 200. Sleep called with 2; the record shows retries=1.
  - `test_retry_after_over_cap_raises_busy`: an interactive client gets `Retry-After: 30` and raises `TmdbBusy` without sleeping.
  - `test_5xx_backs_off_with_jitter_then_gives_up`: three 503s raise `TmdbUnavailable`. Sleeps increase.
  - `test_timeout_counts_as_failure`.
  - `test_404_raises_not_found_without_retry`.
  - `test_open_breaker_short_circuits`: no HTTP request is made.
  - `test_changes_window_over_14_days_rejected`.
  - `test_changes_pages_through_results`.
  - `test_budget_unavailable_raises_busy`. **(Review Focus 1)**
  - `test_no_other_module_imports_httpx`: walk `src/thelist`, and only `catalog/tmdb.py` may contain `import httpx`.
- [ ] **Step 2:** `uv run pytest -q tests/catalog/test_tmdb.py`. Expected: FAIL.
- [ ] **Step 3:** Implement `tmdb.py`.
  - Backoff is `base * 2**attempt + random.uniform(0, base)` with base 0.5 s.
  - Record a `TmdbCall` in `finally`, once per logical call. `retries` counts the extra attempts.
- [ ] **Step 4:** Expected: PASS; full suite, ruff and mypy green.
- [ ] **Step 5:** `git commit -m "feat: budgeted, measured TMDB client"`

### Task 4: Movie import

**Files:**
- Create: `src/thelist/catalog/importer.py`
- Test: `tests/catalog/test_import.py`

**Interfaces:**
- Consumes: `get_client`, `Movie`, `Poster`.
- Produces:
  - `import_movie(tmdb_id: int, *, client: TmdbClient | None = None) -> Movie`. It returns the existing Movie without a TMDB call. Otherwise it fetches and stores the Movie and Posters, then enqueues `download_poster` for the default poster on commit (`transaction.on_commit`). It raises `AdultTitleRejected` or `TmdbError`.
  - `apply_details(movie: Movie, data: dict) -> list[Poster]` returns the posters that need download. It upserts fields and posters, marks posters absent from TMDB `tmdb_removed=True`, and sets `default_poster` from `data["poster_path"]`. It is also used by refresh (Task 7).

- [ ] **Step 1: Write the failing tests**
  - `test_import_creates_movie_and_posters`: fields mapped; `genres == ["Action", "Science Fiction"]`; `imdb_id` taken from `external_ids`.
  - `test_import_sets_default_poster_and_enqueues_download` (uses the in-memory procrastinate fixture).
  - `test_import_existing_makes_no_request`.
  - `test_import_rejects_adult`: no Movie row.
  - `test_import_tmdb_error_leaves_nothing`: a 503 throughout raises `TmdbUnavailable`, and there are no Movie or Poster rows. **(Review Focus 2)**
  - `test_concurrent_import_yields_one_movie`: simulate the race by creating the Movie inside the mocked response callback. `import_movie` returns that row, with no exception. **(Review Focus 3)**
  - `test_apply_details_marks_removed_posters_keeps_rows`.
  - `test_missing_release_date_and_runtime_ok`: `""` and `null` from TMDB give `None`.
- [ ] **Step 2:** `uv run pytest -q tests/catalog/test_import.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
  - Fetch outside the transaction.
  - Write inside `transaction.atomic()`.
  - On `IntegrityError` for `tmdb_id`, return `Movie.objects.get(tmdb_id=...)`.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: import movies and posters from TMDB"`

### Task 5: Search, rate limiting and the search page

**Files:**
- Create: `src/thelist/core/ratelimit.py`, `src/thelist/catalog/search.py`, `src/thelist/catalog/{urls,views}.py`, `templates/catalog/{search,_results,_rate_limited}.html`
- Modify: `src/thelist/urls.py`, `src/thelist/settings.py` (`TRUSTED_PROXIES`)
- Test: `tests/core/test_ratelimit.py`, `tests/catalog/test_search.py`

**Interfaces:**
- Produces:
  - `client_ip(request) -> str`. It uses the right-most `X-Forwarded-For` entry only when `REMOTE_ADDR` is in `settings.TRUSTED_PROXIES`. That setting is a list of CIDRs from env `TRUSTED_PROXY_CIDRS`, default `127.0.0.1/32,172.16.0.0/12`. Otherwise it uses `REMOTE_ADDR`.
  - `ratelimit(group: str, rate_setting: str)` decorator. It uses fixed-window counters in Valkey keyed `rl:{group}:user:{id}` and `rl:{group}:ip:{ip}`. Either one over budget returns 429 with `Retry-After`. HTMX requests get the `catalog/_rate_limited.html` partial. Valkey errors let the request through (fail open) and log a warning.
  - `normalise_query(q: str) -> str`: NFKC, casefold, collapse whitespace, strip, then truncate to 100 chars.
  - `search_movies(q: str, page: int = 1) -> list[SearchResult]`. `SearchResult` is a dataclass with `tmdb_id`, `title`, `year: int | None` and `movie: Movie | None`, the cached local Movie when present. Results come from cache key `tmdb:search:v1:{sha256(norm)}:{page}` (24 h). Adult results are dropped. A normalised query under 2 chars returns `[]` with no call.
  - Views:
    - `GET /movies/search/?q=` (login required, rate-limited `search`) renders the full page, or `_results.html` for HTMX.
    - `POST /movies/import/` (login required, rate-limited `search`) imports, then redirects to the movie page.
    - TMDB errors render "TMDB is busy, try again in a moment" (status 503 for HTMX, message plus page otherwise).

- [ ] **Step 1: Write the failing tests**
  - `test_client_ip_ignores_xff_from_untrusted`.
  - `test_client_ip_uses_rightmost_from_trusted_proxy`.
  - `test_ratelimit_returns_429_with_retry_after`: rate `2/m`, the third call gets 429 and `Retry-After` > 0.
  - `test_ratelimit_per_user_and_per_ip`.
  - `test_ratelimit_fails_open_when_valkey_down`. **(Review Focus 1)**
  - `test_normalise_query` (`"  Alien "` → `"alien"`, `"Ａｌｉｅｎ"` → `"alien"`, a 300-char query gives 100 chars).
  - `test_search_cached_between_variants`: `"Alien"` then `" alien "` make one HTTP request. **(Review Focus 4)**
  - `test_short_query_makes_no_request` (`"a"`).
  - `test_non_latin_query_works` (`"千と千尋"`).
  - `test_adult_results_dropped`.
  - `test_results_show_local_poster_or_placeholder_never_tmdb_url`: the rendered HTML contains no `image.tmdb.org`.
  - `test_search_requires_login`.
  - `test_search_tmdb_busy_shows_friendly_message` (`TmdbBusy` gives no 500). **(Review Focus 1)**
  - `test_import_view_redirects_to_movie_page`.
- [ ] **Step 2:** `uv run pytest -q tests/core/test_ratelimit.py tests/catalog/test_search.py`. Expected: FAIL.
- [ ] **Step 3:** Implement the search page:
  - The input uses `hx-get` with `hx-trigger="input changed delay:300ms, search"`, targets the results list, and keeps `hx-push-url`.
  - Each result is a POST import form (CSRF), or a link when the movie is already cached.
- [ ] **Step 4:** Expected: PASS; djlint, CSP test and full suite green.
- [ ] **Step 5:** `git commit -m "feat: rate-limited TMDB search with cached results"`

### Task 6: Poster image pipeline

**Files:**
- Create: `src/thelist/catalog/images.py`, `src/thelist/catalog/tasks.py`, `src/thelist/catalog/templatetags/posters.py`, `templates/catalog/_poster.html`
- Modify: `pyproject.toml` (`uv add pillow`), `docker/Dockerfile` (only if runtime libs are needed; check first)
- Test: `tests/catalog/test_images.py`

**Interfaces:**
- Produces:
  - `POSTER_WIDTHS = (185, 342, 500, 780)` and `FORMATS = ("avif", "webp", "jpg")`.
  - `render_poster(poster: Poster, original: bytes) -> dict[str, dict[int, str]]`.
    - Opens with `Image.MAX_IMAGE_PIXELS = 40_000_000`.
    - Converts to RGB and strips metadata.
    - Produces widths ≤ original width. If the original is narrower than 185, it emits the original width only.
    - Saves `posters/{tmdb_id}/{sha256(original)[:16]}-{w}.{fmt}` via `default_storage` and returns the names.
  - Task `catalog.download_poster(poster_id: int)` (retry 3, exponential).
    - Skips `ready` posters.
    - Fetches via `get_client(interactive=False).image()` and calls `render_poster`.
    - Sets `ready`, or on bad image data sets `failed` and `error`, incrementing `attempts`; a bad image is not retried.
  - `ensure_posters(movie: Movie) -> None` enqueues pending posters (for Phase 4's poster picker).
  - Template tag `{% poster_picture poster width=342 alt=title %}`.
    - Ready posters render `<picture>` with AVIF/WebP `<source srcset>` and a JPEG `<img>` with width/height.
    - Pending or failed posters render a placeholder `<div>` of the same aspect ratio.

- [ ] **Step 1: Write the failing tests** (they generate test images with Pillow in-memory and use `settings.MEDIA_ROOT = tmp_path`):
  - `test_render_creates_all_widths_and_formats` (1000×1500 input gives 12 files).
  - `test_no_upscaling` (400 px wide gives 185 and 342 only).
  - `test_filenames_content_hashed_and_stable`.
  - `test_metadata_stripped` (no EXIF in the output).
  - `test_download_task_marks_ready`.
  - `test_non_image_bytes_mark_failed` **(Review Focus 5)**.
  - `test_truncated_image_marks_failed` **(Review Focus 5)**.
  - `test_decompression_bomb_marks_failed` **(Review Focus 5)**.
  - `test_failed_poster_can_be_retried` (re-enqueue after fixing the mock gives `ready`).
  - `test_poster_picture_renders_sources`.
  - `test_placeholder_for_pending`.
  - `test_pillow_has_avif`: `PIL.features.check("avif")`.
- [ ] **Step 2:** `uv run pytest -q tests/catalog/test_images.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
  - AVIF quality 50, WebP 75, JPEG 80 progressive.
  - Run `docker compose build` and `docker compose run --rm app manage shell -c "from PIL import features; print(features.check('avif'))"`. Expected: `True`.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: local poster pipeline with AVIF, WebP and JPEG sizes"`

### Task 7: Refresh schedule

**Files:**
- Modify: `src/thelist/catalog/tasks.py`
- Test: `tests/catalog/test_refresh.py`

**Interfaces:**
- Consumes: `apply_details`, `get_client(interactive=False)`, `SyncCursor`, `get_setting("catalog.refresh_interval_days")`.
- Produces:
  - `catalog.refresh_movie(movie_id: int)`:
    - Refetches and calls `apply_details`.
    - Sets `last_synced_at`.
    - `TmdbNotFound` sets `tmdb_missing=True` (the row and its posters stay).
    - `adult` flipping to true sets `is_adult=True`.
    - Changes to the default poster enqueue its download.
  - `catalog.check_changes` (periodic `@app.periodic(cron="17 3 * * *")`):
    - The window runs from the `SyncCursor("tmdb_changes")` value (default: now − 1 day), clamped to the last 14 days, to today.
    - It enqueues `refresh_movie` for cached movies in the changed set, sets `tmdb_changed_at`, then advances the cursor.
  - `catalog.refresh_stale` (periodic hourly `"5 * * * *"`): enqueues up to `max(1, ceil(total_movies / (interval_days * 24)))` movies with `last_synced_at` older than the interval, oldest first.
  - `catalog.prune_tmdb_calls` (daily) deletes `TmdbCall` rows older than 30 days.

- [ ] **Step 1: Write the failing tests**
  - `test_refresh_updates_fields_and_synced_at`.
  - `test_refresh_404_flags_missing_keeps_row`.
  - `test_refresh_adult_flip_hides`: the movie is no longer in `Movie.objects.visible()`.
  - `test_refresh_new_default_poster_enqueues_download`.
  - `test_refresh_keeps_removed_posters`.
  - `test_check_changes_refreshes_only_cached_ids`.
  - `test_check_changes_clamps_window_to_14_days`: a cursor 30 days old gives a request with `start_date` = today − 14.
  - `test_check_changes_advances_cursor`.
  - `test_check_changes_tmdb_down_keeps_cursor`.
  - `test_refresh_stale_spreads_batch`: 240 stale movies at interval 7 days give 2 per run.
  - `test_refresh_stale_skips_fresh`.
  - `test_prune_tmdb_calls`.
- [ ] **Step 2:** `uv run pytest -q tests/catalog/test_refresh.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: scheduled TMDB refresh via changes feed and staleness"`

### Task 8: Movie page, attribution, docs and verification

**Files:**
- Create: `templates/catalog/movie.html`, `src/thelist/catalog/static/img/tmdb-logo.svg`
- Modify:
  - `src/thelist/catalog/{urls,views}.py`;
  - `src/thelist/core/templates/core/about.html`;
  - `src/thelist/core/third_party.py`;
  - `src/thelist/templates/base.html` (nav "Search" link for signed-in users);
  - `.env.example`, `README.md`.
- Test: `tests/catalog/test_pages.py`, `tests/test_pages.py`

**Interfaces:**
- Produces:
  - `GET /movies/<int:tmdb_id>-<slug>/`, public, served only from the DB.
    - An adult or uncached movie gives 404.
    - A wrong slug gives a 301 to the canonical URL.
    - The page shows title, year, runtime, genres, overview, the poster via `poster_picture`, the IMDb link and a "data from TMDB" link.
  - `Movie.get_absolute_url()`.

- [ ] **Step 1: Write the failing tests**
  - `test_movie_page_renders_from_db_without_tmdb_call` (`tmdb_mock` asserts zero requests).
  - `test_movie_page_404_for_adult`.
  - `test_movie_page_404_for_uncached`.
  - `test_wrong_slug_redirects`.
  - `test_movie_page_no_tmdb_image_urls`.
  - `test_about_has_tmdb_logo_and_notice` (the exact notice text, and `img` src ending `tmdb-logo.svg`).
  - `test_third_party_includes_httpx_pillow_tmdb`.
- [ ] **Step 2:** `uv run pytest -q tests/catalog/test_pages.py tests/test_pages.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Logo: download TMDB's official SVG from https://www.themoviedb.org/about/logos-attribution, check it's an SVG with no scripts, and vendor it.
  - Docs:
    - `.env.example` adds `TMDB_READ_TOKEN=` and `TRUSTED_PROXY_CIDRS=`.
    - The README gets a "TMDB setup" section: create an API read access token, plus a note that commercial use needs a TMDB agreement.
- [ ] **Step 4: Verify.**
  - `uv run pytest -q`, `uv run pre-commit run --all-files` and `uv tree --outdated` (nothing outdated). All clean.
  - Compose stack with a real `TMDB_READ_TOKEN`, if the user provides one, else skip and say so:
    - search "matrix";
    - import 603;
    - the poster becomes ready (worker log);
    - the movie page shows a local AVIF;
    - `/readyz` ok.
- [ ] **Step 5:** `git commit -m "feat: movie page, TMDB attribution and catalog docs"`
