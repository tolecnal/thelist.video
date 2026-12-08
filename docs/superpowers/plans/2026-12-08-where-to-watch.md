# Where to Watch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The movie page shows where to stream, rent or buy the movie in the visitor's country, with self-hosted provider logos and a JustWatch credit. The country is a per-user setting, with the site default `NO`.

**Architecture:**
- TMDB's movie fetch appends `watch/providers`.
- `apply_details` stores a trimmed per-country map in `Movie.watch_providers`, upserts `WatchProvider` rows, and queues logo downloads.
- The worker downloads logos through `TmdbClient.image`.
- The movie view resolves the region and renders a block.

**Tech Stack:** Django 6.1, procrastinate, Pillow, TMDB API v3.

**Spec:** `docs/superpowers/specs/2026-12-08-where-to-watch-design.md`

## Global Constraints

- `streaming.default_region` defaults to `"NO"` and is validated against `catalog/data/watch_regions.json`. The new site setting needs a `core` migration.
- `User.watch_region = CharField(max_length=2, blank=True)`. Blank means the site default.
- Group order and labels are Stream (`flatrate`), Free (`free`), With ads (`ads`), Rent (`rent`) and Buy (`buy`).
- Logo files are `providers/{provider_id}-{sha256(logo bytes)[:8]}.png`: one file per provider, with the previous one deleted.
- Logo fetch at `w92`, through `TmdbClient.image` only (`IMAGE_PATH_RE`, byte cap).
- Credit copy: "Streaming data from JustWatch". Heading: "Where to watch in {country}". Empty: "No streaming options known in {country}."
- No remote images. An anonymous request never downloads or writes. No extra TMDB call per page view.
- `POLICY_VERSION` is bumped to `"2026-12-08.1"`. The privacy policy's "Your account" line mentions the streaming country. `tests/test_legal.py` is updated.
- The GDPR export includes `profile.watch_region`.

## Review Focus

1. A movie fetched before this change (`watch_providers` is `None`) shows no block and no error, and `refresh_stale` picks it up as overdue. Pinned in Task 1 (`test_refresh_stale_treats_missing_providers_as_overdue`) and Task 4 (`test_movie_without_provider_data`).
2. A provider whose logo never downloaded (pending or failed) renders as a text chip, never a broken `<img>`. Pinned in Task 4 (`test_pending_logo_renders_text_chip`).
3. A user's saved region later disappears from `watch_regions.json`, or someone posts an invalid code: the form rejects it, and rendering falls back to the site default. Pinned in Task 3 (`test_invalid_region_rejected`) and Task 4 (`test_unknown_user_region_falls_back`).
4. TMDB sends a malformed `watch/providers` (missing keys, non-list groups, a bad `logo_path`, a duplicate provider in one group): it is skipped without raising, and a bad `logo_path` gets no download queued. Pinned in Task 1 (`test_apply_details_skips_malformed_providers`).
5. A logo change at TMDB: the new file is written, the old one is deleted, and the row points to the new one. Pinned in Task 2 (`test_logo_change_replaces_file`).

---

### Task 1: Data — fetch, trim, store; WatchProvider; backfill

**Files:**
- Modify `src/thelist/catalog/tmdb.py`: `movie()` appends `watch/providers`.
- Modify `src/thelist/catalog/models.py`: `Movie.watch_providers` and `WatchProvider`.
- New catalog migration.
- Modify `src/thelist/catalog/importer.py`: `apply_details`.
- Modify `src/thelist/catalog/tasks.py`: `refresh_stale` treats `watch_providers` null as overdue.
- Modify `src/thelist/catalog/admin.py`.
- Test: `tests/catalog/test_watch_providers.py`.

**Interfaces:**
- Produces:
  - `Movie.watch_providers = JSONField(null=True, blank=True)`, shaped `{"NO": {"link": str, "flatrate": [int], "free": [int], "ads": [int], "rent": [int], "buy": [int]}}`.
  - `WatchProvider(provider_id PositiveIntegerField primary_key, name CharField(100), logo_path CharField(100, blank), logo CharField(200, blank), status choices pending/ready/failed default pending, updated_at auto_now)`.
  - `WatchProvider.logo_url -> str` (`MEDIA_URL + logo` when ready, else `""`).
  - `catalog.importer.OFFER_TYPES = ("flatrate", "free", "ads", "rent", "buy")`.
  - `tasks.queue_provider_logo(provider_id: int) -> None`: deferred after commit, with queueing lock `provider-logo-{id}`. The task body comes in Task 2; this task adds a stub that Task 2 fills.

- [ ] **Step 1: Write the failing tests:**
  - `test_movie_request_appends_watch_providers`: the `tmdb_mock` request params `append_to_response` contain `watch/providers`.
  - `test_apply_details_stores_trimmed_providers`: a payload with `NO` flatrate `[{provider_id 8, name Netflix, logo_path /n.jpg, display_priority 2}, {provider_id 76, … priority 1}]` gives `movie.watch_providers["NO"]["flatrate"] == [76, 8]` and the `link` is kept. `"watch/providers" not in movie.raw`. Two `WatchProvider` rows exist.
  - `test_apply_details_queues_logo_once`: queues are seen through `procrastinate_app` jobs named `catalog.download_provider_logo`, with exactly one per new provider. A second apply with the same `logo_path` queues none. A changed `logo_path` queues one and sets `status` to pending.
  - `test_apply_details_skips_malformed_providers`: `results` is not a dict, a group is a string, an entry lacks `provider_id`, `logo_path` is `"../x"`, and a provider is duplicated within a group. There is no exception, the valid entries are kept, a bad path saves the provider with a blank `logo_path` and queues nothing, and the duplicate appears once.
  - `test_refresh_stale_treats_missing_providers_as_overdue`: a movie with a fresh `last_synced_at` and `watch_providers=None` is queued for refresh.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Add `,watch/providers` to `append_to_response`.
  - `apply_details` pops `"watch/providers"` from the data before `movie.raw = data` and parses it via `_watch_providers(raw) -> tuple[dict, dict[int, tuple[str, str]]]`.
  - Upsert the providers, then queue those whose `logo_path` is new or changed and valid.
  - In `refresh_stale`, the overdue filter gains `| Q(watch_providers__isnull=True)`.
  - Admin: `WatchProviderAdmin`, read-only, with a "Retry logo" action that calls `queue_provider_logo`.
- [ ] **Step 4: Run** `pytest tests/catalog -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(catalog): store TMDB watch providers per country`.

### Task 2: Logo download task

**Files:**
- Modify `src/thelist/catalog/tasks.py`: `download_provider_logo`.
- Modify `src/thelist/catalog/images.py`: `render_provider_logo`.
- Test: `tests/catalog/test_provider_logos.py`.

**Interfaces:**
- Consumes: `WatchProvider` and `queue_provider_logo` from Task 1.
- Produces:
  - `@app.task(name="catalog.download_provider_logo", retry=DOWNLOAD_RETRY, pass_context=True) download_provider_logo(context: JobContext | None = None, *, provider_id: int) -> None`.
  - `images.render_provider_logo(original: bytes) -> bytes`: PNG, longest side ≤ 92, RGBA preserved.

- [ ] **Step 1: Write the failing tests** (`tmdb_mock` serves a PNG at `/t/p/w92/n.jpg`, or whatever path the client builds; check `tmdb_mock` usage in `test_images.py`):
  - `test_logo_downloaded_and_ready`: the file `providers/8-<hash8>.png` exists in `default_storage`, `status == "ready"`, and `logo_url` starts with `MEDIA_URL`.
  - `test_logo_change_replaces_file`: after a second download with different bytes, the old file is gone and the new one exists.
  - `test_logo_not_found_marks_failed`: TMDB 404 gives `status == "failed"` and no exception.
  - `test_logo_last_attempt_marks_failed`: a 503 with `context.job.attempts == DOWNLOAD_RETRY.max_attempts` gives failed and no raise. Earlier attempts raise, so it retries.
  - `test_invalid_image_marks_failed`: non-image bytes give failed.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Mirror `download_poster`'s error handling. Write with `images._write_atomic`, and delete the previous `logo` file after the row is saved.
- [ ] **Step 4: Run** `pytest tests/catalog -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(catalog): download and self-host provider logos`.

### Task 3: Regions, user setting, site default, policy and export

**Files:**
- Create `bin/update_watch_regions.py` (fetches `GET /3/watch/providers/regions` through `TmdbClient`, writes sorted `{code: english_name}`).
- Create `src/thelist/catalog/data/watch_regions.json` (generated by running it).
- Create `src/thelist/catalog/regions.py`.
- Modify `src/thelist/accounts/models.py` (`watch_region`), plus a migration.
- Modify `src/thelist/accounts/views.py`: `DisplayNameForm` becomes `ProfileForm` with `display_name` and `watch_region`.
- Modify `src/thelist/accounts/templates/accounts/settings.html` and `src/thelist/accounts/gdpr.py`.
- Modify `src/thelist/core/site_settings.py` (`streaming.default_region` with validation), plus a core migration.
- Modify `src/thelist/settings.py` (`POLICY_VERSION = "2026-12-08.1"`), `src/thelist/core/templates/legal/privacy.html` and `tests/test_legal.py`.
- Test: `tests/accounts/test_watch_region.py`.

**Interfaces:**
- Produces:
  - `regions.REGIONS: dict[str, str]`.
  - `regions.region_name(code: str) -> str`.
  - `regions.region_for(user) -> str`: the user's valid region, else the valid site default, else `"NO"`.

- [ ] **Step 1: Write the failing tests:**
  - `test_regions_file_has_norway`: `REGIONS["NO"] == "Norway"`, and every key matches `^[A-Z]{2}$`.
  - `test_settings_saves_region`: POST `display_name` plus `watch_region=SE` saves it, and the settings page has a `<select name="watch_region">` with an option `value=""` reading "Use site default (Norway)".
  - `test_invalid_region_rejected`: `watch_region=XX` gives a form error and nothing saved.
  - `test_site_default_validated`: `site_settings.validate("streaming.default_region", "xx")` raises `ValidationError`, and `"no"` is normalised to `"NO"`.
  - `test_region_for`: anonymous gives `"NO"`; a user with `"SE"` gives `"SE"`; a user with a code missing from `REGIONS` gives the site default.
  - `test_export_includes_watch_region`: `build_export(user)["profile"]["watch_region"] == "SE"`, and `"session" not in` the dumped blob.
  - `test_legal.py`: the version assert becomes `"2026-12-08.1"`, and the privacy page mentions "streaming country".
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Run `bin/update_watch_regions.py` once in the app container to generate the JSON.
  - The script reads the token via `settings`, never printing it.
  - Validation in `site_settings.validate` gets a special case for `streaming.default_region`: uppercase, then it must be in `REGIONS`.
- [ ] **Step 4: Run** `pytest tests/accounts tests/core tests/test_legal.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(accounts): streaming country setting; policy 2026-12-08.1`.

### Task 4: Movie page block

**Files:**
- Create `src/thelist/catalog/availability.py`.
- Modify `src/thelist/catalog/views.py` (`movie_detail`).
- Create `src/thelist/catalog/templates/catalog/_where_to_watch.html`.
- Modify `catalog/movie.html`.
- Modify `assets/css/input.css` only if needed.
- Test: `tests/catalog/test_where_to_watch.py`.

**Interfaces:**
- Consumes: `regions.region_for` and `region_name`, `WatchProvider` and `logo_url`, `OFFER_TYPES`.
- Produces: `availability.where_to_watch(movie: Movie, region: str) -> dict | None`, returning `{"region", "country", "link", "groups": [{"key", "label", "providers": [WatchProvider]}], "as_of": date | None}`. It returns `None` when `movie.watch_providers is None`, and an empty `groups` list when the region has no offers.

- [ ] **Step 1: Write the failing tests:**
  - `test_block_shows_groups_in_order`: Stream lists Netflix with its ready logo, and Rent comes after Stream. The page contains the heading "Where to watch in Norway", `<img` with `src="/media/providers/8-` and `alt="Netflix"`, "Streaming data from JustWatch", and `href` set to the TMDB link with `rel="noopener noreferrer"`.
  - `test_pending_logo_renders_text_chip`: a pending provider shows its name with no `<img` for it.
  - `test_user_region_used`: a user with `SE` sees "Where to watch in Sweden" and the SE offers.
  - `test_unknown_user_region_falls_back`: a stored region missing from `REGIONS` shows Norway.
  - `test_empty_region_message`: no `NO` key gives "No streaming options known in Norway". Signed-in users also get a link to `accounts:settings`, and anonymous visitors get none.
  - `test_movie_without_provider_data`: `watch_providers=None` gives no block, and the page is 200.
  - `test_no_tmdb_call_on_page_view`: with `tmdb.get_client` monkeypatched to raise, the page is 200.
  - `test_anonymous_page_sets_no_cookie`: the response has no cookies, as AGENTS.md requires.
  - `test_provider_query_count`: queries for 1 provider equal queries for 10.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - `where_to_watch` uses one `WatchProvider.objects.in_bulk(ids)` and keeps TMDB's order.
  - The block sits under the scores section.
  - Logos are 40×40 `<img>` elements with a `loading="lazy"` attribute.
  - The `as_of` value comes from `movie.last_synced_at`.
  - Rebuild Tailwind.
- [ ] **Step 4: Run** `pytest tests/catalog tests/test_pages.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(catalog): where to watch on movie pages`.

### Task 5: Docs and full verification

- [ ] **Step 1:**
  - Add `docs/ops/where-to-watch.md`: the data source, freshness, the logos in `media/providers/` (backed up), regenerating regions, the site default, and the policy bump.
  - Add an AGENTS.md line: provider logos only via the worker, and `watch_region` must be in the export.
- [ ] **Step 2:** Run `uv run pre-commit run --all-files` and the full pytest. Expected: all pass.
- [ ] **Step 3:** Run `docker compose up -d --build --wait`, then queue refreshes for all movies: `docker compose exec -T worker python manage.py shell -c "from thelist.catalog.models import Movie; from thelist.catalog.tasks import queue_refresh; [queue_refresh(pk) for pk in Movie.objects.values_list('pk', flat=True)]"`.
  - Check that `providers/` fills.
  - Check that `/movies/603-the-matrix/` shows "Where to watch in Norway".
  - Check that signed-in users are asked to accept the policy again.
- [ ] **Step 4: Commit** `docs: where to watch operations`.
