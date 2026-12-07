# thelist.movie Phase 6: Deferred Minor Findings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 39 minor findings that the Phase 1–5 final reviews deferred. Leave out #5 (Docker secrets, by the user's choice), #4 and #33, which Phase 5 already fixed.

**Architecture:** There are no new subsystems. Each task fixes one area in place: the page shell, ops/CI, mail, accounts, the TMDB client, catalog views, posters, the list editor, list pages, moderation/metrics and backups. Finding numbers (#N) refer to the list agreed with the user on 2026-12-07.

**Tech Stack:** Django 6.1, HTMX 2.0.11, Alpine.js (CSP build), procrastinate 3.12, httpx, Pillow, django-allauth 65.23.1, restic 0.18.1, GitLab CI (GitLab 19.6 CE, free tier).

**Spec:** `docs/superpowers/specs/2026-12-06-thelist-movie-design.md`

## Global Constraints

- CSP stays `style-src 'self'` and `script-src 'self' 'nonce-…'`. No inline styles and no inline event handlers (Alpine CSP build).
- A private list is never visible to anyone but its owner, including in previews, sitemaps, search engines, caches and the admin UI (spec §4).
- Never exceed or abuse TMDB rate limits, and never hot-link TMDB on page views (spec §4).
- The UI is English, but every user-facing string goes through `gettext`/`gettext_lazy` (spec §3).
- Always use the latest stable dependency versions. Add no new dependencies unless a task names one.
- Every fix is TDD: write the test, watch it fail, then fix.
- Run tests with `uv run pytest -q`, against local Postgres on `localhost:55432` and Valkey on `6379`.
- `uv run python manage.py makemigrations --check --dry-run` must print "No changes detected" at the end of every task.

## Review Focus

1. **Valkey down, then back.** The metrics short-circuit (#39) must start recording again after its 30 s pause, not stay off for good. Pinned in Task 10: `test_metrics_resume_after_pause`.
2. **Unlisted → private → unlisted.** The old share link must 404 and the new one must work. Public → private → public must keep working. Pinned in Task 9: `test_private_round_trip_kills_old_token`.
3. **Mail.** A permanent recipient error must not be retried. A provider outage must still be retried within the 15-minute life of a sign-in code. Pinned in Task 3: `test_transient_failure_retries_within_code_lifetime`.
4. **Admin flags.** They must follow MFA removal and allowlist removal without a new sign-in. The live admin gate must stay the authority. Pinned in Task 4: `test_flags_cleared_when_mfa_removed`.
5. **Truncated poster file.** A file left on disk at the expected name must be rewritten, not reused. Pinned in Task 7: `test_truncated_rendition_is_rewritten`.

---

### Task 1: Page shell (#1, #22, #2, #3)

**Files:**
- Modify: `src/thelist/templates/base.html`, `src/thelist/templates/partials/theme_toggle.html`, `src/thelist/static/js/theme.js`
- Test: `tests/test_pages.py`

**Interfaces:**
- Produces: nothing used by later tasks.

- [ ] **Step 1: Write the failing tests** in `tests/test_pages.py`:
  - `test_htmx_indicator_styles_disabled`: GET `/about/`, parse the `htmx-config` meta content as JSON, and assert `cfg["includeIndicatorStyles"] is False`. `responseHandling` stays unchanged.
  - `test_theme_icons_follow_data_theme_without_alpine`: the theme toggle HTML contains no `x-show`. The sun `<svg>` has the classes `hidden dark:block`, and the moon `<svg>` has `block dark:hidden`.
  - `test_theme_script_survives_blocked_storage`: the inline theme script in `base.html` wraps `localStorage.getItem` in `try`. `static/js/theme.js` wraps `localStorage.setItem` in `try`. Assert on the file text.
- [ ] **Step 2: Run** `uv run pytest tests/test_pages.py -q`. Expected: 3 FAIL.
- [ ] **Step 3: Implement.**
  - Add `"includeIndicatorStyles":false` to the existing htmx-config JSON.
  - Theme icons: use CSS keyed on `data-theme` through Tailwind's `dark:` variant, which is already bound to `[data-theme="dark"]`. The inline head script sets `data-theme` before first paint, so the right icon shows without Alpine. `toggle()` keeps setting `dataset.theme`, and CSS follows it.
  - Wrap storage access in `try { … } catch (e) {}`. If storage is blocked, fall back to the OS preference.
- [ ] **Step 4: Run** `uv run pytest tests/test_pages.py -q && bin/tailwindcss -i assets/css/input.css -o build/static/css/app.css`. Expected: PASS; the CSS builds.
- [ ] **Step 5: Commit** `fix: htmx indicator CSP violation, theme icon flash, blocked localStorage`.

### Task 2: Ops and CI hygiene (#6, #7, #8, #9)

**Files:**
- Modify: `docker/Caddyfile`, `.gitlab-ci.yml`, `renovate.json`, `CONTRIBUTING.md`
- Create: `bin/update_tailwind_checksums.py`
- Test: `tests/test_ci_config.py` (new)

**Interfaces:**
- Produces: `bin/update_tailwind_checksums.py`, with `update(dockerfile: Path, sums_text: str) -> str`, which returns the Dockerfile text with `TAILWIND_SHA256_X64` and `TAILWIND_SHA256_ARM64` replaced. `main()` reads `TAILWIND_VERSION` from `docker/Dockerfile`, fetches `https://github.com/tailwindlabs/tailwindcss/releases/download/v<version>/sha256sums.txt`, and rewrites the file in place.

- [ ] **Step 1: Write the failing tests** in `tests/test_ci_config.py`:
  - `test_media_served_with_nosniff_and_csp`: the `handle_path /media/*` block of `docker/Caddyfile` contains `X-Content-Type-Options nosniff` and `Content-Security-Policy "default-src 'none'; img-src 'self'; sandbox"`.
  - `test_no_dead_dependency_scanning_include`: `yaml.safe_load(.gitlab-ci.yml)["include"]` has no entry containing `Dependency-Scanning`.
  - `test_django_vars_scoped_to_uv_jobs`: the top-level `variables` have none of `DJANGO_DEBUG`, `SECRET_KEY`, `DATABASE_URL` or `CACHE_URL`. `.uv` `variables` has all four.
  - `test_tailwind_checksum_update`: feed `update()` a Dockerfile snippet and a `sha256sums.txt` text listing `tailwindcss-linux-x64` and `tailwindcss-linux-arm64`. Assert both ARG lines now carry the new sums and the rest is unchanged. A sums text missing an arch raises `SystemExit`.
  - `test_renovate_runs_checksum_update`: `renovate.json` has a `packageRules` entry matching depName `tailwindlabs/tailwindcss`, with `postUpgradeTasks.commands` containing `python3 bin/update_tailwind_checksums.py` and `fileFilters` `["docker/Dockerfile"]`.
- [ ] **Step 2: Run** `uv run pytest tests/test_ci_config.py -q`. Expected: 5 FAIL.
- [ ] **Step 3: Implement.**
  - **Caddyfile:** add the headers above inside the media block, next to `Cache-Control`.
  - **CI:** remove the `Jobs/Dependency-Scanning.gitlab-ci.yml` include, with a comment: it is Ultimate-only and produces no job on this GitLab. `pip-audit` covers Python dependencies. Move the four Django variables into `.uv: variables:`.
  - **Checksum script:** stdlib only (`urllib.request`, `re`).
  - **CONTRIBUTING:** one paragraph. Renovate runs the script when the self-hosted Renovate allows the command; if it doesn't, the image build fails on the checksum, and you run `python3 bin/update_tailwind_checksums.py` by hand.
- [ ] **Step 4: Run** `uv run pytest tests/test_ci_config.py -q`. Expected: PASS. Then on the LAN stack: `docker compose up -d caddy` and `curl -skI https://localhost/media/og/<any>`. Expected: both headers present.
- [ ] **Step 5: Commit** `fix: media security headers, CI variable scope, Tailwind checksum updates`.

### Task 3: Mail retries (#10, #11)

**Files:**
- Modify: `src/thelist/mail/tasks.py`
- Test: `tests/test_mail.py`

**Interfaces:**
- Produces: `MailRetry(RetryStrategy)` in `thelist.mail.tasks`, with `PERMANENT: tuple[type[Exception], ...]`.

- [ ] **Step 1: Write the failing tests:**
  - `test_transient_failure_retries_within_code_lifetime`: the sum of `MailRetry` waits over all its retries is at most 900 s, and there are at least 4 retries.
  - `test_permanent_failure_is_not_retried`: with a delivery backend raising `SMTPRecipientsRefused({"a@example.com": (550, b"no")})`, one worker run leaves the job `failed` with `attempts == 1`.
  - `test_signup_survives_mail_provider_down`: with `ExplodingBackend` as the delivery mailer, POST `/accounts/signup/passkey/` with an email plus the consent fields (`CONSENT` from `tests/accounts/test_consent.py`). Assert a 2xx/3xx response, the user exists, and a `mail.deliver` job is queued. Then run the worker: the job is `todo` with `attempts == 1`.
- [ ] **Step 2: Run** `uv run pytest tests/test_mail.py -q`. Expected: the first two FAIL. The third may pass; if so, it is a regression test, so note that in the ledger.
- [ ] **Step 3: Implement** `MailRetry(max_attempts=5, wait=30, linear_wait=60)`. Its waits are 30, 90, 150, 210 and 270 s, 750 s in all. Override `get_retry_decision` to return `None` for `PERMANENT`:
  - `smtplib.SMTPRecipientsRefused`
  - `smtplib.SMTPSenderRefused`
  - `anymail.exceptions.AnymailRecipientsRefused`
  - `anymail.exceptions.AnymailInvalidAddress`
- [ ] **Step 4: Run** `uv run pytest tests/test_mail.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: mail retries fit the sign-in code lifetime; permanent failures not retried`.

### Task 4: Accounts admin and consent (#12, #13, #14, #15)

**Files:**
- Modify: `src/thelist/accounts/admin_access.py`, `signals.py`, `admin.py`, `consent.py`, `social_forms.py`, `tasks.py`
- Test: `tests/accounts/test_admin_access.py`, `test_consent.py`, `test_linking.py`

**Interfaces:**
- Produces: `sync_staff_flags(user: User) -> None` in `admin_access.py`. It sets `is_staff`/`is_superuser` to `is_admin_allowed(user)` and saves only when they change.
- Produces: periodic task `accounts.sync_staff_flags`, hourly at minute 23.

- [ ] **Step 1: Write the failing tests:**
  - `test_flags_need_mfa`: an allowlisted, verified user without MFA signs in, and the flags stay False.
  - `test_flags_cleared_when_mfa_removed`: an admin with a passkey has flags True. Delete the authenticator through allauth's `authenticator_removed` signal path (`Authenticator.delete()` plus `signals.authenticator_removed.send`). Flags become False.
  - `test_flags_follow_allowlist_entry`: create an `AdminAllowlistEntry` for a user with MFA, and flags become True. Delete it, and they become False.
  - `test_gate_sets_flags_for_late_allowlisted_user`: the user is allowlisted after their last sign-in. Their GET `/admin/` returns 200 and leaves flags True.
  - `test_periodic_sync_clears_stale_flags`: `settings.ADMIN_EMAILS` is emptied, and running the task clears the flags.
  - `test_admin_cannot_set_passwords`: an admin GET of `/admin/accounts/user/<pk>/password/` returns 404.
  - `test_reaccept_does_not_duplicate`: POSTing consent twice for the same version leaves 1 `PolicyAcceptance` row.
  - `test_allauth_disconnect_rules_unchanged`: `hashlib.sha256(inspect.getsource(allauth.socialaccount.internal.flows.connect.validate_disconnect).encode()).hexdigest()` equals a pinned constant. Assertion message: "allauth changed validate_disconnect: review DisconnectForm.clean, then update this hash".
  - `test_disconnect_uses_allauth_checks`: with a test adapter override that raises `ValidationError("x", code="custom")` from allauth's flow, the form is invalid. This proves `clean()` now runs allauth's flow instead of skipping it.
- [ ] **Step 2: Run** the three test files. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - **Signal receivers** call `sync_staff_flags` on:
    - `user_logged_in`
    - `allauth.mfa.signals.authenticator_added`, `authenticator_removed` and `authenticator_reset`
    - `post_save` and `post_delete` of `AdminAllowlistEntry`, for every user with a verified address equal to the entry's email, case-insensitive
  - **Admin gate:** `ThelistAdminSite.admin_view` calls `sync_staff_flags` when an allowed user lacks either flag.
  - **Periodic task:** syncs every user with `is_staff | is_superuser` plus every user with a verified address in `admin_emails()`.
  - **Password route:** `UserAdmin.get_urls` drops the `<id>/password/` route.
  - **Consent:** `record_acceptance` uses `get_or_create(user=…, version=…)`.
  - **Disconnect form:** `DisconnectForm.clean` calls `super().clean()`. It catches only a `ValidationError` whose code is `no_password` and then applies the project rule (`get_social_adapter().validate_disconnect`). Every other allauth error propagates.
- [ ] **Step 4: Run** `uv run pytest tests/accounts -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: admin flags follow MFA and allowlist, no admin passwords, single acceptance, allauth disconnect checks`.

### Task 5: TMDB client connections and breakers (#19, #20)

**Files:**
- Modify: `src/thelist/catalog/tmdb.py`
- Test: `tests/catalog/test_tmdb.py`

**Interfaces:**
- Produces:
  - `TmdbClient.__init__(..., http: httpx.Client | None = None, image_breaker: CircuitBreaker | None = None)`.
  - When `image_breaker` is not given, it defaults to `CircuitBreaker("tmdb-images")`. `image()` uses `image_breaker`; JSON calls use `breaker`.
  - `get_client(*, interactive)` reuses one process-wide `httpx.Client` per `(token, interactive)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_get_client_reuses_connection_pool`: `get_client(interactive=True).http is get_client(interactive=True).http`, and the interactive and worker clients differ.
  - `test_image_failures_do_not_pause_api`: 5 image 5xx responses open the image breaker. `movie()` still succeeds against a mock transport.
  - `test_api_failures_do_not_pause_images`: the converse.
- [ ] **Step 2: Run** `uv run pytest tests/catalog/test_tmdb.py -q`. Expected: 3 FAIL.
- [ ] **Step 3: Implement.** The shared client keeps the existing headers and timeout. It is created lazily under a `threading.Lock`. `_request` takes the breaker to use.
- [ ] **Step 4: Run** `uv run pytest tests/catalog -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: reuse TMDB connections; separate breakers for images and API`.

### Task 6: Catalog responses (#16, #21, #23, #29 part: BUSY)

**Files:**
- Create: `src/thelist/core/responses.py`
- Modify: `src/thelist/catalog/views.py`, `src/thelist/lists/item_views.py`, `src/thelist/core/ratelimit.py`
- Test: `tests/catalog/test_search.py`, `tests/catalog/test_import.py`, `tests/lists/test_items.py`

**Interfaces:**
- Produces:
  - `thelist.core.responses.unavailable(response: HttpResponse, reason: str) -> HttpResponse`. It logs `reason` at WARNING on the `thelist.unavailable` logger, sets `response._has_been_logged = True` so that `django.request` does not log the 503 at ERROR, sets `HX-Push-Url: false`, and returns the response.
  - `BUSY` becomes `gettext_lazy` in both views modules.

- [ ] **Step 1: Write the failing tests:**
  - `test_import_unknown_tmdb_id_is_404`: `TmdbNotFound` from the mock makes POST `/movies/import/` return 404, not 503.
  - `test_add_unknown_tmdb_id_says_not_found`: the list editor add returns 200 with "couldn't find that movie on TMDB" in `#list-message`.
  - `test_busy_503_not_logged_as_error`: with `caplog` at WARNING, a TMDB-busy search logs no ERROR record from `django.request` and one WARNING from `thelist.unavailable`.
  - `test_error_results_not_pushed_to_history`: an HTMX search that gets 503 has `HX-Push-Url: false`. An HTMX 429 from `too_many` has it too.
- [ ] **Step 2: Run** the three test files. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - Catch `TmdbNotFound` before `TmdbError`. Import raises `Http404`. The editor add replies `_("We couldn't find that movie on TMDB.")`.
  - Wrap every 503 render in both views modules with `unavailable()`.
  - `too_many` sets `HX-Push-Url: false` for HTMX requests.
- [ ] **Step 4: Run** `uv run pytest tests/catalog tests/lists -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: TMDB 404 is not "busy", busy replies log as warnings, no error URLs in history`.

### Task 7: Posters and refresh (#17, #18, #24, #25)

**Files:**
- Modify: `src/thelist/catalog/images.py`, `src/thelist/catalog/tasks.py`, `src/thelist/catalog/importer.py`
- Test: `tests/catalog/test_images.py`, `tests/catalog/test_refresh.py`

**Interfaces:**
- Produces: `queue_download(poster_id: int) -> None` in `catalog/tasks.py`. It defers on commit with `queueing_lock=f"poster-{poster_id}"` and `lock=f"poster-{poster_id}"`, suppressing `AlreadyEnqueued`. `enqueue_downloads` and `ensure_posters` use it.
- Produces: `MAX_PIXELS = 16_000_000` and `MAX_REFRESH_BATCH = 500`.

- [ ] **Step 1: Write the failing tests:**
  - `test_truncated_rendition_is_rewritten`: write 10 junk bytes at the exact name `render_poster` will use. After `render_poster`, the file decodes as an image of the expected width.
  - `test_rendition_written_atomically`: patch `os.replace` to record calls. Each rendition is written to a temp file in the same directory, then replaced.
  - `test_poster_download_queued_once`: calling `queue_download(pk)` twice in one transaction leaves 1 `catalog.download_poster` job.
  - `test_refresh_stale_catches_up_backlog`: 240 movies, all stale, interval 7 days. One run queues 10 refreshes, which is `ceil(240/24)`, not the steady-state 2.
  - `test_refresh_batch_capped`: with 30 000 stale movies, it queues at most 500.
  - `test_max_pixels_16mp`: a 5000×4000 header is rejected with `InvalidImage`, and 4000×4000 is accepted.
- [ ] **Step 2: Run** both test files. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - Always encode each rendition.
  - Skip the write only when the existing file's size equals the encoded length.
  - Otherwise write through `tempfile.NamedTemporaryFile(dir=…, delete=False)` plus `os.replace`, under `default_storage.path(name)`. Media is local `FileSystemStorage`.
  - Batch: `min(MAX_REFRESH_BATCH, max(steady, ceil(overdue / 24)))`, where `overdue` counts stale movies.
- [ ] **Step 4: Run** `uv run pytest tests/catalog -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: atomic poster writes, one download per poster, stale refresh catches up, smaller pixel cap`.

### Task 8: List editor (#26, #27, #28, #29 labels, #30)

**Files:**
- Modify:
  - `src/thelist/lists/item_views.py`, `src/thelist/lists/views.py`, `src/thelist/lists/models.py`
  - `src/thelist/core/ratelimit.py`
  - `src/thelist/lists/templates/lists/_items.html`, `_item.html`
  - `src/thelist/static/js/lists.js`
- Test: `tests/lists/test_reorder.py`, `test_posters.py`, `test_pages.py`, `tests/core/test_ratelimit.py`

**Interfaces:**
- Produces: `ratelimit(group, rate_setting, *, methods: tuple[str, ...] | None = None)`. When `methods` is given, only requests with those methods count; the others pass through uncounted.

- [ ] **Step 1: Write the failing tests:**
  - `test_order_rejects_superscript_digits`: POST `item=²` to the order endpoint returns 400.
  - `test_choose_poster_rejects_superscript_digits`: POST `poster=²` returns 400.
  - `test_status_message_swaps_inner_html`: the HTMX add response contains `id="list-message"` with `hx-swap-oob="innerHTML"`, so the live region node stays in place.
  - `test_choose_poster_returns_focus_marker`: the choose-poster HTMX response has `id="poster-open-<pk>"` on the opener and `data-focus-opener` on the picker root. `lists.js` has the `posterPicker` component focus the opener on init when that marker is present. It also clears `#picker-<pk>` on close, including on the dialog's `close` event, so polling stops.
  - `test_visibility_labels_lazy`: `MovieList.Visibility.PUBLIC.label` is a lazy proxy, `isinstance(label, Promise)`.
  - `test_form_get_does_not_use_write_budget`: with `ratelimit.write` set to `1/m`, two GETs of `/lists/new/` return 200, and then a POST is still allowed.
  - `test_ratelimit_methods_filter`: a unit test of the decorator with `methods=("POST",)`.
- [ ] **Step 2: Run** the four test files. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - Digits: use `re.fullmatch(r"[0-9]+", v)`.
  - `create` and `edit` use `methods=("POST",)`.
  - Visibility labels use `gettext_lazy`.
  - Run `makemigrations --check`. If Django sees a change, ledger it and add the migration; it would be choices-only.
- [ ] **Step 4: Run** `uv run pytest tests/lists tests/core -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: list editor input, live region, poster picker focus and polling, translatable labels, GETs free`.

### Task 9: List pages (#31, #32, #34, #35)

**Files:**
- Modify: `src/thelist/lists/views.py`
- Test: `tests/lists/test_pages.py`, `tests/lists/test_access.py`, `tests/lists/test_discovery.py`

**Interfaces:**
- Consumes: `MovieList.regenerate_token()` (existing).

- [ ] **Step 1: Write the failing tests:**
  - `test_create_locks_owner_row`: under `CaptureQueriesContext`, a create POST issues a `SELECT … FOR UPDATE` on `accounts_user`.
  - `test_signed_in_home_is_private`: for a signed-in user, the `/` `Cache-Control` contains `private`. For anonymous users it doesn't.
  - `test_private_round_trip_kills_old_token`: unlisted, then private, then unlisted, all through the edit form. The old `/u/<token>/` returns 404 and the new token returns 200. Public → private → public still works at `/l/…`.
  - `test_slug_redirect_is_temporary`: an old slug gets 302 to the current URL. Renaming back and forth never chains into a loop: each old URL returns 302 to the current one.
- [ ] **Step 2: Run** the three test files. Expected: the new tests FAIL. An existing test may assert 301 for slug redirects; update it in this step and ledger the ruling.
- [ ] **Step 3: Implement.**
  - **Create:** `transaction.atomic()` plus `User.objects.select_for_update().get(pk=…)` before counting.
  - **Home:** `patch_cache_control(private=True)` when authenticated.
  - **Share token:** `save_list` regenerates the token when `form.initial["visibility"] != PRIVATE` and the new visibility is `PRIVATE`.
  - **Slug redirect:** `detail` uses `HttpResponseRedirect`. The page's canonical link already tells search engines the real URL.
- [ ] **Step 4: Run** `uv run pytest tests/lists -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: list cap under concurrency, private home cache, revoke links on private, temporary slug redirects`.

### Task 10: Moderation and metrics (#36, #37, #38, #39, #40, #42)

**Files:**
- Modify: `src/thelist/lists/sitemaps.py`, `lists/moderation.py`, `lists/tasks.py`, `lists/admin.py`, `accounts/admin.py`, `accounts/gdpr.py`, `core/tasks.py`, `core/metrics.py`
- Test: `tests/lists/test_moderation.py`, `tests/lists/test_reports.py`, `tests/core/test_metrics.py`, `tests/accounts/test_delete.py`

**Interfaces:**
- Produces:
  - `delete_og_many(lists: Sequence[MovieList]) -> None` in `lists/tasks.py`. It lists `og/` once. `delete_og(lst)` calls `delete_og_many([lst])`.
  - `ModerationActionForm(ActionForm)` with `reason = CharField(required=False, max_length=500)`, used as `UserAdmin.action_form`.

- [ ] **Step 1: Write the failing tests:**
  - `test_sitemap_skips_movies_only_in_moderated_lists`: one movie only in a hidden public list, another only in a suspended user's public list. Neither appears in `/sitemap.xml`. A movie that is also in a normal public list does appear.
  - `test_suspend_requires_reason`: the suspend action with an empty `reason` suspends nobody and shows an error. With `reason="Spam lists"`, the email body contains "Spam lists".
  - `test_moderation_subjects_translatable`: under `translation.override("xx")` with a patched `gettext`, the subject comes through `gettext`. Assert with `mock.patch("thelist.lists.moderation._")`.
  - `test_rollup_has_run_lock`: `rollup_metrics.lock == "core.rollup_metrics"`.
  - `test_metrics_skip_while_valkey_down`: `_valkey` raises. Two `record()` calls make 1 connection attempt.
  - `test_metrics_resume_after_pause`: after `time.monotonic` passes 30 s, `record()` tries again.
  - `test_delete_account_lists_og_dir_once`: a user with 3 lists. Spy on `default_storage.listdir`: `delete_account` calls it at most 2 times, once before commit and once in the on-commit sweep, not 6.
  - `test_dismiss_logs_only_open_reports`: dismissing 1 open and 1 resolved report writes 1 `LogEntry`.
- [ ] **Step 2: Run** the four test files. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - **Sitemap:** filter `list_items__list__hidden_at__isnull=True` and `list_items__list__owner__suspended_at__isnull=True` in the same `.filter()` call as the visibility, so they apply to the same join.
  - **Moderation emails:** subjects use `gettext` inside `translation.override(settings.LANGUAGE_CODE)`, which also covers the body render.
  - **Rollup task:** `lock="core.rollup_metrics"`.
  - **Metrics:** module-level `_paused_until`. A failure sets it to now + 30 s. `record()` returns early while it is paused.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: sitemap moderation filter, suspend reasons, rollup lock, metrics pause on Valkey outage, one og scan, dismiss log`.

### Task 11: Backup tests and image scanning (#41)

**Files:**
- Modify: `docker/backup/selftest.sh`, `.gitlab-ci.yml`
- Test: `tests/test_ci_config.py`, plus the selftest itself

**Interfaces:**
- Produces: CI jobs `build-backup-image` (pushes `$CI_REGISTRY_IMAGE/backup:$CI_COMMIT_SHA`) and `trivy-backup`, with the same Trivy flags as `trivy`.

- [ ] **Step 1: Write the failing checks:**
  - **Selftest:** add a section, "a failing pg_dump is recorded as failed and saves no snapshot". Put a `pg_dump` shim that exits 1 first on `PATH`, then run `backup.sh`. Assert:
    - it exits non-zero;
    - the last `core_backuprun.status` is `failed`;
    - the count of `db`-tagged snapshots is unchanged.
  - **CI config:** `test_backup_image_built_and_scanned` asserts both jobs exist, `trivy-backup` `needs: [build-backup-image]`, and the build uses `-f docker/backup/Dockerfile docker/backup`.
- [ ] **Step 2: Run** `uv run pytest tests/test_ci_config.py -q` and `docker compose run --rm --entrypoint bash backup /usr/local/bin/selftest.sh`. Expected: the pytest test FAILs, and the selftest still passes because it doesn't contain the new section yet.
- [ ] **Step 3: Implement** the shim section and the two CI jobs, with buildx and a registry cache ref of `$CI_REGISTRY_IMAGE/backup:buildcache`. If the pg_dump shim exposes a real gap, for example restic saving a snapshot anyway, fix `backup.sh` and ledger it.
- [ ] **Step 4: Run** the selftest again (Expected: `SELFTEST OK`) and `uv run pytest -q` (Expected: PASS).
- [ ] **Step 5: Commit** `test: failing pg_dump in backup selftest; build and scan the backup image in CI`.
