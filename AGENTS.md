# AGENTS.md

Engineering guardrails and conventions for **thelist.video** (Django 6.1 + Tailwind CSS v4 standalone CLI + HTMX + Alpine.js CSP build + PostgreSQL 19 + Valkey + Caddy + Procrastinate).

## Workflow Guardrails

- **TDD, always**: every feature and fix starts with a failing test (RED), then the minimal code to pass (GREEN). A new test that passes before the change is a broken test; fix the test before the code.
- **Done means verified**: before claiming work is finished, run the full gate below (`pre-commit run --all-files` plus the full pytest suite) and read the output. Report failures as they are; never describe unrun checks as passing.
- **Git and GitLab**: GitLab is `xiro.io`, project `python/thelist` (`GITLAB_HOST=xiro.io glab ... -R python/thelist`). Never commit to `main` directly: branch, push, open a merge request. The project allows fast-forward merges only and requires a green pipeline, so rebase on `origin/main` before merging. Commit, push, open MRs and merge only when the user asks for that step.
- **Latest dependencies**: use the newest stable release of every package, image and tool. Check PyPI or the registry live instead of trusting memory. Keep the Renovate checksum targets passing after a bump.
- **Privacy of the operator**: never print `.env` values (check key presence with `grep -c '^KEY=' .env`). Never put the user's email, name or other personal details in external requests, commit messages, fixtures or test data.
- **Environment**: the host is headless; the user opens `https://dev.thelist.video` from the LAN. Production (`https://thelist.video`, live since 2026-12-12) runs on its own VM behind Nginx Proxy Manager and is deployed only by the manual GitLab `deploy-production` job (`deploy/production.sh`, `docs/ops/production.md`). Never touch production from this host; when a change needs manual steps there (`.env` edits, runbooks), list them for the user. The shell is zsh: quote URLs that contain `?` or `&`. Dev mail goes through Resend (`docs/ops/mail.md`), from `no-reply@dev.thelist.video`. Without `EMAIL_URL` or `MAIL_DELIVERY_BACKEND`, mail (sign-in and re-authentication codes) goes to the console backend: read it with `docker compose logs --since 10m worker`.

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

## Testing Conventions

- **Admin tests need a real admin**: `force_login` fires `user_logged_in`, which runs `sync_staff_flags` and resets a hand-set `is_staff`. Use `settings.ADMIN_EMAILS = [user.email]`, the `passkey_for(user)` fixture, and `mfa_login` / `record_mfa_session` for the fresh-MFA session the admin requires (`ADMIN_SESSION_MAX_AGE`).
- **Old domain**: `tests/test_branding.py` fails on any occurrence of the old domain in the repo. Where a test needs that string, build it by concatenation (`"thelist." + "movie"`).
- **Policy version**: bumping `POLICY_VERSION` makes every signed-in user accept again. `PolicyAcceptance.version` is `max_length=20`. Update `tests/test_legal.py` along with it.
- **Query counts**: filter captured queries narrowly (by table and owner id), so unrelated queries such as sessions and site settings don't make the test flaky.
- **pre-commit**: `ruff` may fix files while committing. Re-stage and commit again; never bypass hooks with `--no-verify`.
- **Live checks**: after `docker compose up -d --build --wait`, smoke-test with `curl -sk --resolve dev.thelist.video:443:127.0.0.1 'https://dev.thelist.video/...'`.

## Accessibility Guardrails (WCAG 2.1 AA)

- Preserve the `.skip-link` ("Skip to main content") and `<main id="main-content" tabindex="-1">` landmark in `src/thelist/templates/base.html`.
- Keep global `:focus-visible` outlines, `@media (prefers-reduced-motion: reduce)`, and `@media (forced-colors: active)` rules in `assets/css/input.css`.
- Interactive toggle controls (such as `.share-option-btn`) must use unlayered high-contrast active styling (≥4.5:1 contrast), `aria-pressed`, and a non-color indicator (e.g., `.share-option-check` checkmark) plus `aria-live="polite"` status announcements.

## Security, Privacy & Data Guardrails

1. **Centralized list authorization**: Every list visibility check must go through `thelist.lists.access` (returning 404 for private, moderated, or unauthorized lists). Do not re-implement visibility rules in views (`watch_views`, `diary_views`, `catalog.views`); add a helper to `access` instead.
   - **Share links are secrets**: an unlisted list's `share_token`, `share_url()` and `canonical_url()` may be rendered only to the list's owner, or in a response to a request that itself presented that token (`get_list_by_token`). A bookmark, watch checklist, diary entry, movie page, export, card or feed must never hand a non-owner the *current* token: the owner may have regenerated it to revoke access, or the list may have been public when it was saved. For non-owners, link only to `PUBLIC` lists.
2. **GDPR data export (`src/thelist/accounts/gdpr.py`)**:
   - Mask other users' non-public/moderated list titles as `"(no longer public)"`.
   - Never include the substring `"session"` anywhere in serialized export keys or values (`tests/accounts/test_export.py::test_export_has_no_secrets` asserts `"session" not in blob.lower()`); use `"watch_checklists"` instead of `"watch_sessions"`.
3. **Caching & privacy headers**:
   - Private/unlisted lists and personal pages (`/diary/`, `/edit/`) must set `X-Robots-Tag: noindex, nofollow` and `Cache-Control: private, no-store`.
   - Public pages rendering user-specific state (signed-in controls or the `tl_list_view` preference cookie) must set `Cache-Control: private`. Plain anonymous visits without `?view=` or cookies must set zero cookies.
4. **Cache & TMDB safety**:
   - Valkey cache uses `JsonRedisSerializer` (never pickle).
   - All TMDB HTTP/image calls go exclusively through `thelist.catalog.tmdb.TmdbClient` with `IMAGE_PATH_RE` validation and streamed byte caps (`MAX_IMAGE_BYTES`).
   - Provider logos (`media/providers/`) are downloaded only by the worker (`catalog.download_provider_logo`), never on a request; pages show a text chip until a logo is ready. Streaming data comes only from the TMDB movie fetch (`watch/providers`), credited "Streaming data from JustWatch". `User.watch_region` must stay in the GDPR export.
   - MDBList calls go only through `thelist.catalog.mdblist.MdblistClient`, from the worker (`catalog.sync_mdblist`), never on the request path; pages read `MovieScores` only. Its key is a URL query parameter: keep the `httpx`/`httpcore` loggers at WARNING, never put a request URL or chained httpx exception in an error, and keep `apikey=` scrubbing in `core.errors.scrub`. See `docs/ops/mdblist.md`.
   - CSV exports neutralize spreadsheet formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`).
5. **Rate limits and resource bounds**:
   - Requests the page makes by itself (polls) use `@ratelimit(..., quiet=True)`, which answers 204 when over the limit.
   - Expensive endpoints (image rendering, imports, exports) get their own rate group and `ratelimit.*` site setting (`ratelimit.card`, `ratelimit.list_export`). The `poll` budget (300/m) is for cheap requests only. A new `ratelimit.*` key in `DEFAULTS` needs a `core` migration (the `SiteSetting.key` choices).
   - Anything an anonymous request can cause to be written to `MEDIA_ROOT` (`og/`, `thumbs/`) must be bounded per object and pruned when stale. Share-card variants are drawn in memory and never stored; only the list's own preview lives in `og/`, and `render_og` prunes the list's other files. Backups include `og/`.
   - Per-user background work (bulk imports) needs a cap on queued or running jobs per user (`transfer.MAX_ACTIVE_IMPORTS`). Stuck jobs are failed by `lists.fail_stale_imports`. TMDB calls share one budget with interactive search.
   - htmx swaps only 2xx and 429 responses (`responseHandling` in `base.html`). An error meant for the user must use one of those, or it is silently dropped.
6. **Background tasks (procrastinate)**: tasks that need retry state use `pass_context=True` with an optional `JobContext`. `job.attempts` counts *previous* attempts, so the final run has `attempts == max_attempts`. Mark a job's row FAILED on its last attempt, and never leave a row in RUNNING when the task raises.
7. **Cache values** must be JSON-serializable (`JsonRedisSerializer`): no `datetime`, `set`, `bytes` or model instances. Store ISO strings and plain dicts.
8. **Secrets**: Never commit or print `.env` values. `backup` must never receive app secrets (`SECRET_KEY`, `FIELD_ENCRYPTION_KEYS`, OAuth/TMDB tokens), and `app`/`worker` must explicitly blank out backup credentials.

## Docker, Compose & CI Guardrails

- Keep `build:` on `app` only in `compose.yaml` (`worker` reuses `${THELIST_IMAGE:-thelist:dev}` and waits for `app` to be healthy).
- Maintain runtime hardening on all Compose services: `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `pids_limit`, `read_only: true` + `tmpfs` on stateless runtimes (`app`, `worker`, `valkey`, `caddy`), `init: true` on `app`/`worker`/`backup`, and `internal: true` on `db` and `cache` networks.
- Valkey is a disposable cache. With `read_only` + a small `/data` tmpfs it must not snapshot: run it with `--save "" --appendonly no`, plus `--maxmemory` and the `volatile-lru` eviction policy, so counters stored without a TTL (MDBList's daily budget) are never evicted. Every other cache write must set a TTL. Otherwise a full tmpfs fails BGSAVE, and `stop-writes-on-bgsave-error` then rejects every write.
- The app and worker connect as `APP_DB_USER` (`thelist_app`), never the postgres superuser: it owns the app's database and every object in `public`, but has no superuser, `CREATEDB` or `CREATEROLE`. Migrations must not need more (no `CREATE EXTENSION` beyond what ships enabled). The superuser stays for the container and backups (`BACKUP_DATABASE_URL`); `app`/`worker` blank `POSTGRES_PASSWORD` and `BACKUP_DATABASE_URL`. See `docs/ops/database-roles.md`.
- The worker healthcheck reads procrastinate's heartbeat (`procrastinate_workers.last_heartbeat`), not just database reachability.
- Backup scripts take database passwords out of URLs with `docker/backup/dburl.sh` (`db_conn VAR URL`, which percent-decodes into `PGPASSWORD`); don't inline that parsing again.
- The image's `app` and `worker` roles run `manage.py check --deploy --fail-level ERROR` first, so they refuse `DEBUG` (`thelist.E002`). DEBUG belongs to `compose.dev.yaml`, whose commands skip that check.
- Valkey runs as its image's `valkey` user (`user: "999:1000"`), and its healthcheck passes the password in `VALKEYCLI_AUTH`, never `-a` (arguments show in `ps`).
- HSTS `preload` is opt-in (`HSTS_PRELOAD=1`); don't hard-code it in settings or the Caddyfile.
- Every variable a backup script reads must reach the `backup` service. Its `environment:` is an explicit allowlist, and `entrypoint.sh` filters again in `write_env`, so keep the two lists in step (non-S3 restic backends included).
- CI: `lint` and `test` run on merge requests only; `main` reuses the MR's image (`build-image` retags it). A failing MR pipeline blocks the merge, so never push to `main` to get around it.
- Keep `docker/backup/Dockerfile` major Postgres version aligned with the `postgres` service (`postgres:19-alpine` for `pg_dump` 19 compatibility) and keep Renovate checksum targets (`bin/update_checksums.py`, `tests/test_ci_config.py`, `tests/test_compose.py`) passing.
