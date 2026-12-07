# Phase 8: self-refreshing posters, search thumbnails, add-to-lists, favicon, lean main CI

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Posters appear without a reload; search hits show locally cached TMDB thumbnails; a search hit can be added to several of your lists in place; a clapperboard favicon; the `main` pipeline reuses the MR's image instead of re-running everything.

**Architecture:**
- HTMX polling fragments replace placeholders once the worker has the poster or thumbnail.
- A new `catalog.fetch_thumb` job stores small WebP thumbnails under `media/thumbs/`.
- A lazily loaded checklist menu calls a quick-add endpoint that reuses `import_movie` and `add_movie`.
- The favicon PNG/ICO files are drawn with Pillow.
- CI: lint and test jobs are skipped on `main`; the image is retagged when the MR built it.

**Tech Stack:** Django 6.1, HTMX, Alpine (CSP build), procrastinate, Pillow, GitLab CI (docker buildx imagetools).

**Spec:** `docs/superpowers/specs/2026-12-07-search-posters-add-to-lists-favicon-design.md` (extends `docs/superpowers/specs/2026-12-06-thelist-movie-design.md`).

## Global Constraints

- Browsers never contact TMDB. The CSP stays as is (`img-src 'self' data:`), with no inline styles or scripts.
- Only `poster_path` values that TMDB returned in a cached search are ever fetched; never a value sent by the client.
- Adding to lists is add-only and owner-only, with the write rate limit, the `lists.max_items` cap and the adult-title refusal of the existing add.
- Polls stop when nothing is pending: at most 20 polls (posters, 3 s) and 10 polls (search results, 2 s).
- Use the latest dependency versions. Pre-commit (ruff, mypy, djlint) passes on every commit.

## Review Focus

1. A user who is not the list's owner posts quick-add with someone else's `short_id`: 404, and nothing is added (Task 4 `test_quick_add_other_users_list_404`).
2. A search result row for a movie already in the database whose default poster is still pending: it must poll the poster endpoint, not queue a thumbnail (Task 3 `test_known_movie_pending_poster_polls_not_thumb`).
3. A client posts or polls with a forged `poster_path`: no job is ever queued with that path (Task 3 `test_thumb_path_only_from_cached_search`).
4. The poster poll endpoint for a `failed` poster: it returns the placeholder without poll attributes, so polling stops (Task 2 `test_failed_poster_stops_polling`).
5. A direct push to `main` with no MR-built image: the `main` pipeline must still produce `:latest` (Task 5 `test_main_build_falls_back_to_full_build`).

---

### Task 1: Clapperboard favicon

**Files:**
- Create: `bin/make_favicons.py`, `src/thelist/static/img/favicon.svg`, `src/thelist/static/img/favicon.ico`, `src/thelist/static/img/apple-touch-icon.png`
- Modify: `src/thelist/templates/base.html`, root `urls.py` (`/favicon.ico` redirect to the static file), `.gitignore` (exception for the script)
- Test: `tests/test_pages.py`

- [ ] **Step 1: Write the failing tests:**
  - `test_base_links_favicons`: the home page has `rel="icon"` with `type="image/svg+xml"` pointing at `favicon.svg`, `rel="icon"` with `sizes="32x32"` (or `any`) for the `.ico`, and `rel="apple-touch-icon"`.
  - `test_root_favicon_redirects`: `GET /favicon.ico` returns 301 to the static `favicon.ico`.
  - `test_favicon_files_valid`: the `.ico` opens with Pillow and contains 16 and 32 px sizes; the PNG is 180×180; the SVG parses as XML with a `viewBox`.
- [ ] **Step 2: Run** `uv run pytest tests/test_pages.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - **`bin/make_favicons.py`:** holds the clapperboard geometry once, on a 32×32 grid: a slate with a striped clapper top, tilted.
    - It writes the SVG from that geometry, in brand red `#d7263d` with a white outline.
    - It draws the ICO (16, 32) and the PNG (180) with Pillow's `ImageDraw` at 8× and downsamples them with LANCZOS.
    - Run it and commit its output.
  - **`base.html`** links all three files.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `feat: clapperboard favicon`

### Task 2: Pending posters refresh themselves

**Files:**
- Modify: `src/thelist/catalog/templatetags/posters.py`, `src/thelist/catalog/templates/catalog/_poster.html`, `src/thelist/catalog/views.py`, `src/thelist/catalog/urls.py`
- Test: `tests/catalog/test_poster_poll.py` (new)

**Interfaces:**
- Produces:
  - `poster_picture(poster, width=342, alt="", poll=True)`: when the poster exists and is `pending`, the placeholder carries `hx-get="{% url 'catalog:poster' poster.pk %}?w=<width>&alt=<alt>&n=<k>"`, `hx-trigger="load delay:3s"` and `hx-swap="outerHTML"`.
  - View `catalog.views.poster_fragment(request, poster_id)`, named `catalog:poster`. It renders `catalog/_poster.html` for the poster and passes on `n+1`. At `n >= 20` it renders without poll attributes.
  - `failed` posters and a missing poster render without poll attributes; a missing poster is a 404.

- [ ] **Step 1: Write the failing tests:**
  - `test_pending_poster_placeholder_polls`: the tag output for a pending poster contains `hx-get` with `/posters/<pk>/` and `n=1`.
  - `test_ready_poster_fragment`: once the poster is set ready with files, `GET /posters/<pk>/?w=64&n=1` returns a `<picture>` and no `hx-get`.
  - `test_failed_poster_stops_polling`: a failed poster returns the placeholder without `hx-get`.
  - `test_poll_limit`: at `n=20` the pending placeholder has no `hx-get`.
  - `test_poster_fragment_unknown_404`.
  - `test_list_item_pending_poster_polls`: the list editor's item markup for a movie whose default poster is pending contains the poll.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The route is `posters/<int:poster_id>/` in the catalog URLs.
  - Clamp `w` to 16–780, and limit `alt` to 200 characters (it is escaped by the template).
  - The general page-view rate limit applies, as on other GET views.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `feat: pending posters replace their placeholder once ready`

### Task 3: Search thumbnails for movies we don't have yet

**Files:**
- Modify: `src/thelist/catalog/search.py`, `src/thelist/catalog/tasks.py`, `src/thelist/catalog/images.py`, `src/thelist/catalog/templates/catalog/_results.html`, `src/thelist/lists/templates/lists/_add_results.html`, `src/thelist/catalog/views.py`, `src/thelist/lists/item_views.py`
- Create: `src/thelist/catalog/templates/catalog/_thumb.html`
- Test: `tests/catalog/test_thumbs.py` (new)

**Interfaces:**
- Produces:
  - `SearchResult` gains `poster_path: str` (`""` when there is none). The cache key prefix becomes `tmdb:search:v2:`.
  - `thumb_name(tmdb_id: int) -> str`, which returns `"thumbs/<tmdb_id>.webp"`.
  - `thumb_url(tmdb_id) -> str | None`: the file's URL if it exists.
  - `render_thumb(data: bytes) -> bytes`: WebP, 154 px wide, metadata stripped, `MAX_PIXELS` cap; raises `InvalidImage` otherwise.
  - The task `catalog.fetch_thumb(tmdb_id: int, poster_path: str)`: queueing lock `thumb-<tmdb_id>`, `priority=-1`, retries as `download_poster`.
  - `queue_thumbs(results: list[SearchResult]) -> bool`: returns True if any row is pending. It queues only for rows where `movie` is None, `poster_path` is set and no thumb file exists.
  - The periodic task `catalog.prune_thumbs` (cron `"45 4 * * 0"`) deletes thumbs whose mtime is more than 30 days old.
  - Both result templates render, per row:
    - a ready local poster, else
    - a known movie with a pending poster: the Task 2 poll, else
    - the thumbnail `<img>` if the file exists, else
    - a placeholder.
  - The results container gets `hx-get` (same URL plus `poll=<k>`), `hx-trigger="load delay:2s"` and `hx-swap="outerHTML"` while `pending` and `k < 10`.

- [ ] **Step 1: Write the failing tests:**
  - `test_search_rows_carry_poster_path`.
  - `test_unknown_hit_queues_thumb_once`: two searches give one job (queueing lock).
  - `test_known_movie_pending_poster_polls_not_thumb`.
  - `test_thumb_rendered_when_file_exists`.
  - `test_fetch_thumb_writes_webp_without_token`: uses the mock TMDB image route; no Authorization header is sent.
  - `test_thumb_path_only_from_cached_search`: GET the search with `poster_path=/evil.jpg` in the query string; the queued job's `poster_path` equals the one from the TMDB payload.
  - `test_results_poll_until_ready_and_stop_at_10`.
  - `test_prune_thumbs_removes_old_files`.
  - `test_add_results_show_thumbs`: in the list editor search.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Write the thumbnail with the Task 7 (phase 6) `_write_atomic`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `feat: search hits show locally cached TMDB thumbnails`

### Task 4: Add a movie to your lists from search and the movie page

**Files:**
- Modify: `src/thelist/lists/item_views.py`, `src/thelist/lists/urls.py`, `src/thelist/catalog/urls.py` (or the lists URLs, for `my-lists`), `src/thelist/catalog/templates/catalog/_results.html`, `src/thelist/catalog/templates/catalog/movie.html`, `src/thelist/static/js/lists.js` (an Alpine component for the menu, if needed)
- Create: `src/thelist/lists/templates/lists/_add_menu.html`, `src/thelist/lists/templates/lists/_add_menu_row.html`
- Test: `tests/lists/test_quick_add.py` (new)

**Interfaces:**
- Produces:
  - `GET /movies/<int:tmdb_id>/my-lists/` (login required), named `lists:my_lists`. It renders `_add_menu.html`, the user's lists newest first, each with an `in_list` flag.
  - `POST /lists/<short_id>/items/quick-add/` (login, owner, `ratelimit("write", ...)`), named `lists:item_quick_add`, with the body `tmdb_id`.
    - With HTMX, it renders `_add_menu_row.html` for that list: ticked and disabled on success or when the movie is already there; otherwise the row with an inline error.
    - Without HTMX, it redirects to the referring movie page with a Django message.
  - Error texts reuse the existing add's messages, adding "This list is full" (with the cap).
  - The button shows only when the user is signed in and has at least one list.

- [ ] **Step 1: Write the failing tests:**
  - `test_menu_lists_users_lists_with_state`.
  - `test_quick_add_adds_and_returns_ticked_row`.
  - `test_quick_add_already_in_list_returns_ticked`.
  - `test_quick_add_list_full_inline_error`.
  - `test_quick_add_other_users_list_404`.
  - `test_quick_add_adult_refused`.
  - `test_quick_add_imports_unknown_movie`: with the TMDB mock.
  - `test_quick_add_queues_og`.
  - `test_search_result_has_add_to_list_button_only_with_lists`.
  - `test_movie_page_has_add_menu_no_js_form`: the movie page includes a plain `<form method="post">` per list for signed-in owners.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Factor the shared import-and-add logic out of `item_views.add` into `_import_and_add(lst, tmdb_id) -> tuple[ListItem | None, str]` (the message), so both views use it.
  - The menu is a `<details>`/`<summary>` with `hx-get` loading the checklist on toggle, so it needs no JavaScript to open. Each checkbox does `hx-post` on change, and Esc closes the menu (Alpine).
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `feat: add a movie to your lists from search and the movie page`

### Task 5: Lean main pipeline with fast-forward merges

**Files:**
- Modify: `.gitlab-ci.yml`, `CONTRIBUTING.md` (merge flow)
- Test: `tests/test_ci_config.py`

**Interfaces:**
- Produces:
  - `.lint-and-test` rules: jobs in the lint and test stages run only when `$CI_COMMIT_BRANCH != $CI_DEFAULT_BRANCH`. That is MR pipelines and branch pipelines; `pip-audit`, `gitleaks` and SAST included.
  - On `main`, `build-image` and `build-backup-image` first run `docker buildx imagetools inspect "$IMAGE:$CI_COMMIT_SHA"`:
    - if it succeeds, `docker buildx imagetools create -t "$IMAGE:latest" "$IMAGE:$CI_COMMIT_SHA"` (app only);
    - otherwise the normal build and push, as today.
  - Trivy jobs still run on `main`, catching CVEs published since the MR.

- [ ] **Step 1: Write the failing tests:**
  - `test_lint_and_test_skipped_on_main`: every job in the `lint`/`test` stages has a rule excluding the default branch.
  - `test_main_reuses_mr_image`: the `build-image` script contains `imagetools inspect` and `imagetools create -t "$CI_REGISTRY_IMAGE:latest"`.
  - `test_main_build_falls_back_to_full_build`: the script still contains the `buildx build` command, after the inspect check.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Keep the GitLab template jobs (SAST, secret detection) on MRs only, via `rules` overrides.
  - In CONTRIBUTING, describe the merge flow: fast-forward only, pipelines must succeed, and "Rebase" in the MR when `main` has moved.
- [ ] **Step 4: Run** `uv run pytest -q` and `uvx yamllint==1.38.0 .gitlab-ci.yml`. Expected: PASS and no output. **Commit:** `ci: main reuses the MR's image; lint and tests run on MRs only`
