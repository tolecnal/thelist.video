# AGENTS.md

Engineering guardrails and conventions for **thelist.video** (Django 6.1 + Tailwind CSS v4 standalone CLI + HTMX + Alpine.js CSP build + PostgreSQL 19 + Valkey + Caddy + Procrastinate).

## Local Development & Verification Commands

- **Tailwind CSS rebuild** (required whenever `assets/css/input.css` or template classes change):
  ```bash
  ./bin/tailwindcss -i assets/css/input.css -o build/static/css/app.css --minify
  ```
- **Lint & format**:
  ```bash
  uv run ruff format --check .
  uv run ruff check .
  uv run djlint src --lint
  ```
- **Type check & migration drift check** (against local test Postgres on `55432` and Valkey on `6379`):
  ```bash
  DJANGO_DEBUG=1 SECRET_KEY=ci-only DATABASE_URL=postgres://thelist:thelist@localhost:55432/thelist CACHE_URL=redis://localhost:6379/0 uv run mypy src
  DJANGO_DEBUG=1 SECRET_KEY=ci-only DATABASE_URL=postgres://thelist:thelist@localhost:55432/thelist CACHE_URL=redis://localhost:6379/0 uv run python manage.py makemigrations --check --dry-run
  ```
- **Full test suite**:
  ```bash
  DJANGO_DEBUG=1 SECRET_KEY=ci-only DATABASE_URL=postgres://thelist:thelist@localhost:55432/thelist CACHE_URL=redis://localhost:6379/0 uv run pytest -q
  ```
- **Deploy local test stack (`https://dev.thelist.video`)**:
  ```bash
  docker compose up -d --build --wait
  curl -sk --http1.1 --resolve dev.thelist.video:443:127.0.0.1 https://dev.thelist.video/readyz
  ```

## Strict CSP & Frontend Guardrails

1. **Zero inline styles or unsafe scripts**: `SECURE_CSP` forbids `unsafe-inline`, `unsafe-eval`, inline `style="..."` attributes, and external CDN scripts/styles/images (`img-src 'self' data:`). Put all styling, animations, progress bars (`<progress>`), and cover backdrops in `assets/css/input.css` and self-hosted static/media files.
2. **Alpine.js CSP build (`alpine-csp.min.js`)**:
   - Do not use inline JS expressions in `x-*` attributes; bind simple property/method names registered via `window.Alpine.data(...)` in `src/thelist/static/js/lists.js` or `theme.js`.
   - **`this.$el` scoping trap**: Inside `x-on:*` event handlers, `this.$el` resolves to the element the directive is attached to (e.g., the clicked `<button>`), **not** the `x-data` component root. Always query via `this.$refs.<name>` / `this.$root`, or read `this.$el.dataset` inside `init()`.
   - Accept `(event)` explicitly in `x-on:*` handlers (`const ev = event || this.$event`).
3. **Theme detection (`localStorage.theme`)**:
   - Django Admin shares `localStorage.theme` and writes `"auto"` for system theme. Public pages (`base.html`, `theme.js`) must treat any value other than `"light"` or `"dark"` as OS `prefers-color-scheme`, and must wrap all `localStorage` calls in `try { ... } catch (e) {}`.
4. **Template invariants enforced by tests**:
   - Keep `<p id="list-message" hx-swap-oob="innerHTML">` as the live status region on list item swaps (`tests/lists/test_pages.py`).
   - Keep `href="/" class="text-lg font-bold` on the brand link (`tests/lists/test_discovery.py`).
   - Anonymous list views must never emit `sortable.min` or `drag-handle` (`tests/lists/test_reorder.py`).
   - Keep `x-data="copyLink"` scoped to unlisted lists (`tests/lists/test_pages.py`).
   - Avoid HTML entities like `&#10;` in template attributes (`djlint` H023).

## Accessibility Guardrails (WCAG 2.1 AA)

- Preserve the `.skip-link` ("Skip to main content") and `<main id="main-content" tabindex="-1">` landmark in `src/thelist/templates/base.html`.
- Keep global `:focus-visible` outlines, `@media (prefers-reduced-motion: reduce)`, and `@media (forced-colors: active)` rules in `assets/css/input.css`.
- Interactive toggle controls (such as `.share-option-btn`) must use unlayered high-contrast active styling (≥4.5:1 contrast), `aria-pressed`, and a non-color indicator (e.g., `.share-option-check` checkmark) plus `aria-live="polite"` status announcements.

## Security, Privacy & Data Guardrails

1. **Centralized list authorization**: Every list visibility check must go through `thelist.lists.access` (returning 404 for private, moderated, or unauthorized lists).
2. **GDPR data export (`src/thelist/accounts/gdpr.py`)**:
   - Mask other users' non-public/moderated list titles as `"(no longer public)"`.
   - Never include the substring `"session"` anywhere in serialized export keys or values (`tests/accounts/test_export.py::test_export_has_no_secrets` asserts `"session" not in blob.lower()`); use `"watch_checklists"` instead of `"watch_sessions"`.
3. **Caching & privacy headers**:
   - Private/unlisted lists and personal pages (`/diary/`, `/edit/`) must set `X-Robots-Tag: noindex, nofollow` and `Cache-Control: private, no-store`.
   - Public pages rendering user-specific state (signed-in controls or the `tl_list_view` preference cookie) must set `Cache-Control: private`. Plain anonymous visits without `?view=` or cookies must set zero cookies.
4. **Cache & TMDB safety**:
   - Valkey cache uses `JsonRedisSerializer` (never pickle).
   - All TMDB HTTP/image calls go exclusively through `thelist.catalog.tmdb.TmdbClient` with `IMAGE_PATH_RE` validation and streamed byte caps (`MAX_IMAGE_BYTES`).
   - CSV exports neutralize spreadsheet formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`).
5. **Secrets**: Never commit or print `.env` values. `backup` must never receive app secrets (`SECRET_KEY`, `FIELD_ENCRYPTION_KEYS`, OAuth/TMDB tokens), and `app`/`worker` must explicitly blank out backup credentials.

## Docker, Compose & CI Guardrails

- Keep `build:` on `app` only in `compose.yaml` (`worker` reuses `${THELIST_IMAGE:-thelist:dev}` and waits for `app` to be healthy).
- Maintain runtime hardening on all Compose services: `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `pids_limit`, `read_only: true` + `tmpfs` on stateless runtimes (`app`, `worker`, `valkey`, `caddy`), `init: true` on `app`/`worker`/`backup`, and `internal: true` on `db` and `cache` networks.
- Keep `docker/backup/Dockerfile` major Postgres version aligned with the `postgres` service (`postgres:19-alpine` for `pg_dump` 19 compatibility) and keep Renovate checksum targets (`bin/update_checksums.py`, `tests/test_ci_config.py`, `tests/test_compose.py`) passing.
