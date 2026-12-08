# MDBList Ratings and Parental Guide Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When `MDBLIST_API_KEY` is set, every movie gets Rotten Tomatoes, IMDb, Metacritic
and Letterboxd scores plus a parental guide. The worker fetches them, the movie page shows
them, and lists sort by them.

**Architecture:** A `catalog.MovieScores` row per movie, filled only by the worker:
`catalog/mdblist.py` is the HTTP client and `catalog/mdblist_sync.py` parses responses and
decides what to fetch. An hourly procrastinate task (also queued after each import) does the
backfill, ratings refresh in batches of 200, and the parental refresh. Pages only read the
table.

**Tech Stack:** Django 6.1, httpx, procrastinate, Valkey (daily budget counter), HTMX/
Tailwind templates.

**Spec:** `docs/superpowers/specs/2026-12-08-mdblist-ratings-design.md`

## Global Constraints

- Base URL `https://api.mdblist.com`. The key goes only in query parameter `apikey`.
- Single: `GET /tmdb/movie/{tmdb_id}/?append_to_response=parental`. Batch: `POST /tmdb/movie/`
  with JSON `{"ids": [...]}`, at most 200 IDs, no `parental`, unknown IDs absent.
- Sources: `tomatoes` → RT critics (`score`, 0–100; `fresh`), `popcorn` → RT audience
  (`score`), `imdb` → `value` 0–10, `metacritic` → `score`, `letterboxd` → `value` 0–5.
  `null` means no data.
- The key must never appear in logs, exception messages, Sentry events, page output or
  exports.
- No MDBList call on the web request path. No third-party images (CSP).
- Site settings: `mdblist.refresh_interval_days` = 7, `mdblist.parental_refresh_days` = 90,
  `mdblist.daily_budget` = 800. New `DEFAULTS` keys need a `core` migration.
- Without a key: no requests, no score row, no credit, no score sort options.
- Credit text: "Ratings and parental guide via MDBList".
- AGENTS.md guardrails apply (TDD, JSON-only cache values, CSP, a11y, `quiet` polls).

## Review Focus

1. httpx logs request URLs at INFO and the root logger is INFO, so an unsilenced `httpx`
   logger would leak the key. Pinned in Task 1 (`test_key_never_logged`).
2. MDBList returns `null` scores, missing sources, or an empty `ratings` list. Fields stay
   `None`, and nothing raises. Pinned in Task 2 (`test_apply_handles_nulls_and_missing`).
3. The daily budget runs out or a `429` arrives mid-backfill. The run stops cleanly and the
   next hour resumes where it left off. Pinned in Task 3 (`test_stops_on_429` and
   `test_respects_daily_budget`).
4. A movie unknown to MDBList (404 single / absent from batch) is not asked for every hour.
   Pinned in Task 3 (`test_unknown_movie_not_retried_hourly`).
5. Sorting a list where most movies lack scores: unscored movies come last, keeping their
   custom order. Pinned in Task 5 (`test_score_sort_puts_unscored_last`).

---

### Task 1: Settings, budget and HTTP client

**Files:**
- Modify: `src/thelist/settings.py` (`MDBLIST_API_KEY`, `LOGGING["loggers"]`)
- Modify: `src/thelist/core/site_settings.py` (3 defaults), new `core` migration
- Modify: `src/thelist/core/errors.py` (`scrub` redacts `apikey=`)
- Create: `src/thelist/catalog/mdblist.py`
- Modify: `.env.example` (`MDBLIST_API_KEY=` with a comment)
- Test: `tests/catalog/test_mdblist_client.py`

**Interfaces:**
- Produces:
  - `settings.MDBLIST_API_KEY: str` (from `env_secret`, default `""`)
  - `mdblist.enabled() -> bool`
  - `class MdblistError(Exception)`, `class MdblistRateLimited(MdblistError)` with
    `retry_after: int`, `class MdblistUnavailable(MdblistError)`,
    `class MdblistBudgetExhausted(MdblistError)`
  - `class MdblistClient(api_key: str, *, transport: httpx.BaseTransport | None = None)`,
    with `movie(tmdb_id: int) -> dict | None` (404 returns `None`) and
    `movies(tmdb_ids: Sequence[int]) -> list[dict]` (raises `ValueError` on more than 200)
  - `mdblist.get_client() -> MdblistClient`
  - `mdblist.take_budget() -> None`: raises `MdblistBudgetExhausted` once today's (UTC)
    counter reaches `mdblist.daily_budget`. It counts in Valkey key
    `mdblist:used:<YYYY-MM-DD>` with a 2-day TTL, and fails closed (raises) when Valkey is
    unreachable.

- [ ] **Step 1: Write the failing tests** (an `httpx.MockTransport` router, as in `tests/catalog/conftest.py`):
  - `test_movie_sends_key_and_parental`: the request URL path is `/tmdb/movie/603/`, the query has `apikey=k-secret` and `append_to_response=parental`, and the returned dict equals the JSON body.
  - `test_movie_404_returns_none`
  - `test_movies_posts_ids_and_caps_at_200`: the POST body is `{"ids": [603, 550]}`; 201 IDs raise `ValueError`.
  - `test_429_raises_rate_limited_with_retry_after`: `Retry-After: 120` gives `retry_after == 120`.
  - `test_5xx_and_network_errors_raise_unavailable_without_key`: `"k-secret" not in str(exc)`, for both a 503 and an `httpx.ConnectError` raised by the transport.
  - `test_key_never_logged`: with `caplog.at_level(logging.DEBUG)` around a call, `"k-secret"` is in no record. Also `settings.LOGGING["loggers"]["httpx"]["level"] == "WARNING"` (and the same for `httpcore`).
  - `test_take_budget_counts_per_day`: with `daily_budget` set to 2 via `SiteSetting`, two calls pass and the third raises `MdblistBudgetExhausted`.
  - `test_enabled_follows_setting`: `settings.MDBLIST_API_KEY = ""` gives False.
  - `test_sentry_scrub_redacts_apikey`: `scrub({"breadcrumbs": {"values": [{"data": {"url": "https://api.mdblist.com/x?apikey=k-secret"}}]}}, {})` returns no `k-secret`.
- [ ] **Step 2: Run** `pytest tests/catalog/test_mdblist_client.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the interfaces above.
  - The client uses its own `httpx.Client` (timeout 10s, `User-Agent` = `tmdb.USER_AGENT`) and is created lazily once per process.
  - Every `httpx.HTTPError` becomes `MdblistUnavailable(type(e).__name__)`, raised `from None`, so the original URL (which carries the key) is not chained.
  - Add `"loggers": {"httpx": {"level": "WARNING"}, "httpcore": {"level": "WARNING"}}` to `LOGGING`.
  - `scrub`: replace `apikey=[^&\s"']+` with `apikey=[redacted]` in every string in the event (walk it recursively).
  - Add the three `DEFAULTS`, then run `makemigrations core`.
- [ ] **Step 4: Run** the test file. Expected: PASS. Also run `pytest tests/core -q`.
- [ ] **Step 5: Commit** `feat(catalog): MDBList client with daily budget; never log the key`.

### Task 2: `MovieScores` model and response parsing

**Files:**
- Modify: `src/thelist/catalog/models.py`, plus a new `catalog` migration
- Modify: `src/thelist/catalog/admin.py` (read-only inline on `Movie`)
- Create: `src/thelist/catalog/mdblist_sync.py` (parsing part)
- Create: `tests/catalog/fixtures/mdblist_matrix.json`: the trimmed real response for TMDB 603 (keys `title, year, ids, ratings, parental, age_rating, certification, commonsense_media, updated`)
- Test: `tests/catalog/test_mdblist_parse.py`

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces:
  - `class MovieScores(models.Model)`, with:
    - `movie = OneToOneField(Movie, CASCADE, related_name="scores")`
    - `rt_critic, rt_critic_votes, rt_audience, rt_audience_votes, metacritic, metacritic_votes`: `PositiveIntegerField(null=True)`
    - `rt_certified_fresh = BooleanField(default=False)`
    - `imdb_rating = DecimalField(3,1,null)`, `imdb_votes`
    - `letterboxd_rating = DecimalField(3,2,null)`, `letterboxd_votes`
    - `links = JSONField(default=dict)`, `parental_age = PositiveSmallIntegerField(null)`, `certification = CharField(20, blank)`, `parental = JSONField(default=list)`
    - `fetched_at = DateTimeField(null, db_index)`, `parental_fetched_at = DateTimeField(null, db_index)`
    - `has_any_score` property
  - `mdblist_sync.apply(movie: Movie, data: dict | None, *, with_parental: bool) -> MovieScores`: `update_or_create`. Sets `fetched_at` to now, and `parental_fetched_at` too when `with_parental`. `data=None` clears the scores (an unknown movie).
  - `MovieScores.source_url(source: str) -> str`: an absolute link built from `links`:
    - `tomatoes` → `https://www.rottentomatoes.com{path}`
    - `metacritic` → `https://www.metacritic.com/movie{path}`
    - `letterboxd` → `https://letterboxd.com{path}`
    - `imdb` → `https://www.imdb.com/title/{movie.imdb_id}/` (MDBList's imdb `url` is not a path)
    - otherwise `""`

- [ ] **Step 1: Write the failing tests:**
  - `test_apply_matrix_fixture`:
    - `rt_critic == 83`, `rt_critic_votes == 209`, `rt_certified_fresh is True`
    - `rt_audience == 85`
    - `imdb_rating == Decimal("8.7")`, `imdb_votes == 2298660`
    - `metacritic == 73`, `letterboxd_rating == Decimal("4.20")`
    - `parental_age == 15`, `certification == "M"`
    - `parental` has 4 entries, each with keys `key, label, level, score, summary`; violence level `"Severe"`
    - `source_url("tomatoes") == "https://www.rottentomatoes.com/m/matrix"`
  - `test_apply_without_parental_keeps_existing_guide`: apply the fixture with parental, then a batch-shaped dict (no `parental` key) with `with_parental=False`. The parental fields are unchanged, and `parental_fetched_at` stays the same.
  - `test_apply_handles_nulls_and_missing`: `ratings` is empty, or has `{"source": "tomatoes", "score": None}`, or an unknown source, or `parental` is None. All score fields are None, and there is no exception.
  - `test_apply_none_marks_unknown`: `apply(movie, None, with_parental=True)` creates a row with all scores None and `fetched_at` set.
  - `test_parental_summary_length_capped`: a 5,000-character summary is stored truncated to 1,000 characters.
- [ ] **Step 2: Run** `pytest tests/catalog/test_mdblist_parse.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the model, the migration (`makemigrations catalog -n moviescores`), `apply`, and an admin inline with every field read-only. Scores are clamped to their scale (scores 0–100, IMDb 0–10, Letterboxd 0–5); out-of-range values become None.
- [ ] **Step 4: Run** the test file. Expected: PASS.
- [ ] **Step 5: Commit** `feat(catalog): MovieScores model and MDBList response parsing`.

### Task 3: The sync task (backfill, refresh, new imports)

**Files:**
- Modify: `src/thelist/catalog/mdblist_sync.py` (selection and `run`)
- Modify: `src/thelist/catalog/tasks.py` (`sync_mdblist` task and `queue_mdblist_sync`)
- Modify: `src/thelist/catalog/importer.py` (`transaction.on_commit(queue_mdblist_sync)` after a new movie is saved)
- Test: `tests/catalog/test_mdblist_sync.py`

**Interfaces:**
- Consumes: Task 1 (`enabled`, `get_client`, `take_budget`, errors), Task 2 (`apply`).
- Produces:
  - `mdblist_sync.run(client: MdblistClient, *, now: datetime | None = None) -> dict[str, int]`, returning the counts `{"new", "refreshed", "parental"}`.
  - `tasks.sync_mdblist(timestamp: int | None = None)`: periodic, cron `"35 * * * *"`, `queueing_lock="catalog.sync_mdblist"`. A no-op when not `enabled()`.
  - `tasks.queue_mdblist_sync() -> None`: defers once (swallows `AlreadyEnqueued`), and does nothing when disabled.

`run` works through three phases in order. It stops all phases on `MdblistRateLimited` or `MdblistBudgetExhausted`, and logs `MdblistUnavailable` before stopping.
1. **New movies:** no `scores` row, not `is_adult`, not `tmdb_missing`, oldest `pk` first. For each, `take_budget()`, then `client.movie(id)`, then `apply(..., with_parental=True)`.
2. **Ratings refresh:** `fetched_at` older than `refresh_interval_days`, oldest first, in chunks of 200. For each chunk, `take_budget()` once, then `client.movies(ids)`, then `apply(..., with_parental=False)` for each returned item, and `apply(movie, None, with_parental=False)` for IDs missing from the result.
3. **Parental refresh:** `parental_fetched_at` older than `parental_refresh_days`. Same as phase 1.

- [ ] **Step 1: Write the failing tests** (a fake client object recording calls; `make_movie`):
  - `test_backfills_new_movies_with_parental`
  - `test_refreshes_stale_ratings_in_batches_of_200`: 450 stale rows give 3 `movies()` calls of 200, 200 and 50.
  - `test_refreshes_stale_parental`
  - `test_skips_adult_and_missing`
  - `test_stops_on_429`: the second `movie()` raises; 1 movie is saved, and the next `run` continues from the second.
  - `test_respects_daily_budget`: with budget 2, at most 2 client calls.
  - `test_unknown_movie_not_retried_hourly`: `movie()` returns None; a second `run` within the interval makes 0 calls.
  - `test_task_noop_without_key`: `settings.MDBLIST_API_KEY = ""` makes `sync_mdblist()` call nothing.
  - `test_import_queues_sync` (using the `procrastinate_app` fixture): `import_movie` of a new movie with a key set leaves a `catalog.sync_mdblist` job.
  - `test_sync_is_periodic`: the cron is `"35 * * * *"`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Imports stay lazy where `importer` and `tasks` would otherwise import each other in a cycle.
- [ ] **Step 4: Run** `pytest tests/catalog -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(catalog): hourly MDBList sync with backfill, refresh and import hook`.

### Task 4: Movie page and About page

**Files:**
- Modify: `src/thelist/catalog/views.py` (`movie_detail` context: `scores` and `mdblist_enabled`; `select_related("scores")`)
- Modify: `src/thelist/catalog/templates/catalog/movie.html` (score row and parental guide)
- Modify: `src/thelist/core/templates/core/about.html` and `src/thelist/core/views.py` (or wherever `about` renders) for the MDBList credit
- Modify: `assets/css/input.css` only if needed (no inline styles)
- Test: `tests/catalog/test_scores_display.py`

**Interfaces:** Consumes `MovieScores`, `source_url`, `mdblist.enabled()`.

- [ ] **Step 1: Write the failing tests:**
  - `test_movie_page_shows_scores_and_links`: the page contains `83%`, `85%`, `8.7`, `73`, `4.2`, `href="https://www.rottentomatoes.com/m/matrix"` with `rel="noopener` and `Ratings and parental guide via MDBList`.
  - `test_movie_page_parental_guide`: a `<details` element containing `Parental guide`, `15+`, `Severe` and the violence summary.
  - `test_no_key_hides_everything`: with the key empty and a scores row present, none of those strings appear, and neither does `MDBList`.
  - `test_missing_scores_not_rendered`: only `rt_critic` is set, so `Metacritic` and `Letterboxd` labels are absent.
  - `test_about_credits_mdblist_only_when_enabled`
  - `test_no_mdblist_requests_on_page_view`: monkeypatch `mdblist.get_client` to raise; the page still returns 200.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The score row sits next to the existing TMDB `★` rating, as `<dl>` pairs: label (`Rotten Tomatoes`, `RT audience`, `IMDb`, `Metacritic`, `Letterboxd`), then value.
  - External links use `rel="noopener noreferrer"` and `target="_blank"`.
  - The parental guide is `<details><summary>Parental guide · 15+</summary>`, then per category the label, a level badge and the summary.
  - Text is translatable. Rebuild Tailwind.
- [ ] **Step 4: Run** the tests, plus `pytest tests/catalog tests/test_csp*.py -q` (or whichever file asserts there is no `style=`). Expected: PASS.
- [ ] **Step 5: Commit** `feat(catalog): show MDBList scores and parental guide on movie pages`.

### Task 5: List sorting and list views

**Files:**
- Modify: `src/thelist/lists/access.py` (`SORT_OPTIONS`, `visible_items`, `select_related("movie__scores")`)
- Modify: `src/thelist/lists/views.py` (pass `sort_options` filtered by `mdblist.enabled()`)
- Modify: `src/thelist/lists/templates/lists/_items_table.html` and `_item_expanded.html` (RT critics and IMDb)
- Test: `tests/lists/test_score_sorting.py`

**Interfaces:**
- Produces:
  - Sort keys `rt_critic_desc`, `rt_audience_desc`, `imdb_desc` and `metacritic_desc`, with labels `Rotten Tomatoes (critics)`, `Rotten Tomatoes (audience)`, `IMDb rating` and `Metacritic`.
  - `access.SCORE_SORTS: frozenset[str]`
  - `access.sort_options(include_scores: bool) -> tuple[tuple[str, Any], ...]`

- [ ] **Step 1: Write the failing tests:**
  - `test_score_sort_puts_unscored_last`: 3 movies with RT 90, None, 60 in custom order B, A, C give the order 90, 60, None.
  - `test_score_sorts_hidden_without_key`: the detail page's sort `<select>` lacks `rt_critic_desc` when the key is empty, and has it when set.
  - `test_score_sort_param_ignored_without_key`: `?sort=imdb_desc` with no key falls back to custom order.
  - `test_table_and_expanded_show_rt_and_imdb`: `?view=table` contains `83%` and `8.7` when the key is set.
  - `test_list_query_count_unchanged`: `select_related` adds no queries per item (assert the count for 1 item equals the count for 5).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Sorting uses `F("movie__scores__rt_critic").desc(nulls_last=True), "position", "pk"`.
  - `clean_sort` is passed an `allow_scores` flag (`clean_sort(value, allow_scores=False)`). Update the callers in `views.py`, `watch_views.py` and `item_views.py`.
  - Unknown sorts become `"custom"`.
- [ ] **Step 4: Run** `pytest tests/lists -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(lists): sort by RT, IMDb and Metacritic; show scores in table and expanded views`.

### Task 6: Docs and full verification

**Files:** `docs/ops/` (a new `mdblist.md`: the key, tiers and budget, backfill timing), `AGENTS.md` (the key never logged; no MDBList calls on the request path).

- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** Run `uv run pre-commit run --all-files` and the full pytest. Expected: all pass.
- [ ] **Step 3:** Run `docker compose up -d --build --wait`. Then run `docker compose exec -T worker python manage.py shell -c "from thelist.catalog.tasks import sync_mdblist; sync_mdblist()"`. Check that `MovieScores` rows exist, that the movie page for TMDB 603 shows scores, that the worker logs contain no `apikey=`, and that `X-RateLimit-Remaining` dropped by roughly (number of movies + 1).
- [ ] **Step 4: Commit** `docs: MDBList operations and guardrails`.
