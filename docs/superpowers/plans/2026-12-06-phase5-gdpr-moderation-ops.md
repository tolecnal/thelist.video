# thelist.movie Phase 5: GDPR, Moderation, Admin Dashboards & Backups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The site can launch:
- people can read the privacy policy and terms, download their data and delete their account;
- signed-in users can report lists, and admins can hide lists and suspend users;
- admins see request, TMDB, job and backup health on dashboards;
- the database and media are backed up nightly, encrypted, with a tested restore.

**Architecture:**
- GDPR features live in `accounts`.
- Moderation state is two timestamps, `MovieList.hidden_at` and `User.suspended_at`. Both are enforced in the one place that already decides visibility, `thelist.lists.access`, so the sitemap, home, profile, movie page, `/l/`, `/u/` and link previews all follow without per-view code.
- Metrics:
  - Request metrics are buffered in Valkey by a middleware.
  - TMDB metrics come from the existing `TmdbCall` rows.
  - A per-minute job rolls both up into one Postgres table, `MetricRollup`.
  - Admin dashboards draw server-rendered SVG charts.
- Backups:
  - A separate `backup` Compose service (postgres:19-alpine + restic) runs nightly from crond.
  - Each run is recorded in a `BackupRun` table that the dashboard reads.

**Tech Stack:** Phase 1–4 stack, plus:
- restic 0.18.1 (Alpine package; AES-256 encrypted repository, S3-compatible);
- sentry-sdk 3.0.2 (optional, off unless `SENTRY_DSN` is set).

There is no JS chart library: charts are SVG rendered in Python.

**Spec:** `docs/superpowers/specs/2026-12-06-thelist-movie-design.md`. Sections: §4 anti-goals, §11 moderation, §12 GDPR, §13 admin, §14 backup encryption, §19 ops, §20 builder's choices.

**Builds on:** `main` at 655b605 (Phases 1–4 merged). Branch: `phase5-gdpr-ops`.

## Global Constraints

- **Legal.**
  - Data controller: the site owner, an individual in Norway.
  - Supervisory authority: Datatilsynet.
  - Minimum age 13.
  - The texts are a generic EU/EEA starting point for the owner to review, **not legal advice**, and they say so.
- **Data processors named in the privacy policy:** hosting, backup storage, Google and GitHub (identity providers), TMDB, the mail provider and the error tracker (only when enabled).
- **Policy version.** A new `POLICY_VERSION` makes every signed-in user re-accept through the existing `PolicyGateMiddleware`.
- **Account deletion.**
  - Hard delete of the user, lists, items, social accounts, MFA devices, email addresses, policy acceptances, exports and OG images.
  - No soft-delete.
  - Confirmation and recent reauthentication are both required.
- **Export.**
  - JSON with profile, linked providers, lists, items, notes, policy acceptances and reports made.
  - Built by a background job and downloadable only by its owner.
  - Expires after **7 days**.
  - **Never contains secrets**: no MFA secrets or recovery codes, no OAuth tokens, no sessions, no password hash.
- **Moderation.**
  - A hidden list is 404 to everyone but its owner, who sees a "hidden by moderation" notice. Its OG image is deleted and it drops out of the sitemap.
  - A suspended user can sign in, but reaches only account settings, export, delete, logout and the legal pages. All their lists are 404 publicly, their OG images are deleted, and they are emailed.
  - Report button: on public lists, signed-in non-owners only, rate-limited (`ratelimit.report` default `5/h`).
- **Metrics.**
  - Per-minute rollups store count, errors (5xx), 4xx, 429, retries and p50/p95/p99 latency.
  - Raw samples are not kept: Valkey buffers last ≤ 1 h; `TmdbCall` raw rows are kept 2 days, down from 30.
  - Rollups are kept **90 days**.
  - **No user identifiers or IPs** in metrics.
  - Request metrics key on the URL pattern name, never the raw path.
- **IPs.** Any client IP written to logs is truncated to **/24 (IPv4) or /48 (IPv6)**.
- **Dashboards.**
  - Ranges are 24 h / 7 d / 30 d.
  - They show request and TMDB performance, token-bucket headroom, refresh backlog, worker heartbeat, job failures, flagged movies (TMDB 404s), open reports and the last backup.
  - Only `ThelistAdminSite` serves them, so everyone else gets 404.
- **Backups.**
  - Nightly `pg_dump` (custom format) and the media volume, sent to an S3-compatible restic repository.
  - Encrypted by restic, using `RESTIC_PASSWORD` from env and never stored in the DB.
  - Retention `--keep-daily 30`.
  - The restore procedure is documented in `docs/ops/backups.md` and exercised by `docker/backup/selftest.sh`.
- **Error tracking.** Optional and env-configured (`SENTRY_DSN`), with `send_default_pii=False`.
- **Project conventions.**
  - CSP stays strict.
  - All UI strings are translatable.
  - Latest stable dependency versions.
  - New libraries get a `THIRD_PARTY` entry.
  - Email addresses are never shown publicly.

## Review Focus

1. **Deleting an account while its jobs are in flight.**
   - Deleting while an OG render or data export is queued or running leaves no OG file, no export row and no error loop.
   - Jobs for a missing user or list are no-ops.
   - Test in Task 2.
2. **A suspended user's content leaking through a side door.**
   - A suspended user's unlisted `/u/` links, OG files, sitemap entries, home and profile cards, and the movie page "In public lists" section all hide their lists.
   - Every HTMX editor endpoint refuses them.
   - Test in Task 4.
3. **Secrets or other people's data in an export.**
   - An export never includes another user's lists, the TOTP secret, recovery codes, social tokens or the password hash.
   - Downloading someone else's export, or an expired one, gives 404.
   - Test in Task 3.
4. **Metrics under failure.**
   - With Valkey down, requests still succeed (fail open).
   - Running the rollup job twice, or after a crash mid-flush, never double counts.
   - 10,000 distinct list URLs collapse to one route key.
   - Test in Task 6.
5. **Backup failure being silent.**
   - When the repository is unreachable or `pg_dump` fails, the run is recorded `failed` with a message, and the dashboard turns red after 26 h with no success.
   - Retention never deletes the newest snapshot.
   - Test in Tasks 7 and 8.

---

## File Structure

```
src/thelist/accounts/
  gdpr.py            # build_export(user) -> dict, delete_account(user)
  tasks.py           # accounts.export_data, accounts.prune_exports
  models.py          # + suspended_at, suspension_reason, DataExport
  views.py           # + export_start, export_status, export_download, delete_account_view
  middleware.py      # + SuspendedUserMiddleware
  templates/accounts/{delete.html,_export.html}, templates/legal/{privacy.html,terms.html}
src/thelist/lists/
  models.py          # + hidden_at, hidden_reason, Report
  access.py          # + moderation rules, can_have_preview()
  moderation.py      # hide_list, unhide_list, suspend_user, unsuspend_user
  views.py           # + report
  admin.py           # ReportAdmin, MovieListAdmin actions
src/thelist/core/
  ips.py             # truncate_ip()
  metrics.py         # RequestMetricsMiddleware, record(), flush helpers, percentiles()
  models.py          # + MetricRollup, MetricFlush, BackupRun
  tasks.py           # + core.rollup_metrics (* * * * *), core.prune_metrics (daily)
  charts.py          # line_chart_svg()
  dashboard.py       # admin dashboard views
  templates/admin/dashboard/{index,requests,tmdb}.html
docker/backup/       # Dockerfile, backup.sh, restore.sh, selftest.sh, crontab
docs/ops/backups.md
```

---

### Task 1: Legal pages (privacy policy and terms)

**Files:**
- Create: `src/thelist/core/templates/legal/{privacy.html,terms.html}`
- Modify: `src/thelist/core/views.py` (`privacy`, `terms` render the new templates), `src/thelist/settings.py` (`POLICY_VERSION = "2026-12-07"`, `LEGAL_CONTACT_EMAIL` env, default `privacy@thelist.movie`)
- Test: `tests/test_legal.py`

**Interfaces:**
- Produces: `/privacy/` and `/terms/`, each showing `Version {{ POLICY_VERSION }}` (a context value from the view).

- [ ] **Step 1: Write the failing tests**
  - `test_privacy_names_controller_authority_and_processors`: the page contains:
    - "Datatilsynet" and "Norway";
    - "13";
    - "not legal advice";
    - each processor: "Google", "GitHub", "TMDB", "backup";
    - the contact email from settings;
    - the rights: "access", "rectification", "erasure", "portability", "object", "complain";
    - retention values: "90 days" for metrics and "30 days" for backups;
    - "strictly necessary" for cookies.
  - `test_terms_mention_age_and_moderation`: contains "13", "hide" and "suspend".
  - `test_pages_show_policy_version`.
  - `test_new_policy_version_prompts_reacceptance`: a user who accepted `"2026-12-06"` is redirected to `/accounts/consent/`.
- [ ] **Step 2:** `uv run pytest -q tests/test_legal.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Write the texts as plain, short sections.
  - The privacy policy covers:
    - the data held: account, email, display name, lists and notes, provider ids, passkeys/MFA metadata;
    - the purposes and lawful bases: contract for the service; legitimate interest for security, rate limiting and metrics;
    - processors, retention, rights and how to exercise them (export and delete in settings, or the contact email);
    - no tracking cookies, and data transfers (providers may process outside the EEA under SCCs).
  - Wrap every string in `{% translate %}`/`{% blocktranslate %}`.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: privacy policy and terms drafts (policy version 2026-12-07)"`

### Task 2: Account deletion

**Files:**
- Create: `src/thelist/accounts/gdpr.py`, `templates/accounts/delete.html`
- Modify: `accounts/views.py`, `accounts/urls.py`, `templates/accounts/settings.html` (enable the button), `lists/tasks.py` (render task no-ops for missing lists, which it already does; assert it)
- Test: `tests/accounts/test_delete.py`

**Interfaces:**
- Consumes: `thelist.lists.tasks.delete_og(lst)`.
- Produces:
  - `delete_account(user: User) -> None` in `gdpr.py`:
    1. For each of the user's lists, call `delete_og`.
    2. `user.delete()`, inside `transaction.atomic()`.
    3. On commit, run `delete_og` again for each `short_id` collected in step 1, which catches a render that finished meanwhile.
  - `GET|POST /accounts/delete/` (`accounts:delete`):
    - login required, and wrapped in allauth's `reauthentication_required` (which the user's own provider or passkey satisfies);
    - POST needs `confirm=yes`, else re-render with an error;
    - on success: log out, then redirect to `/` with a message "Your account and all your lists have been deleted."

- [ ] **Step 1: Write the failing tests**
  - `test_delete_requires_login_and_reauth`: uses the `fresh_login` fixture for the positive case. A plain `force_login` gets redirected to `/accounts/reauthenticate/`.
  - `test_delete_requires_confirm`.
  - `test_delete_removes_everything`:
    - the user has 2 lists with items, a social account, a passkey, an email address, a policy acceptance and a rendered OG file;
    - afterwards each of those models has 0 rows for that user;
    - the OG files are gone and the session is logged out;
    - movies remain.
  - `test_delete_keeps_other_users_data`.
  - `test_delete_racing_og_render_leaves_no_file` **(Review Focus 1)**: a render writes `og/<short_id>-x.jpg` after the first `delete_og`, simulated by patching `delete_og` to create the file on its first call. After commit, nothing matches `og/<short_id>-*`.
  - `test_jobs_for_deleted_user_or_list_are_noops` **(Review Focus 1)**: `lists.tasks.render_og(list_id=<gone>)` and `accounts.tasks.export_data(export_id=<gone>)` return without error. (The export task is added in Task 3; this test lands there.)
- [ ] **Step 2:** `uv run pytest -q tests/accounts/test_delete.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: self-service account deletion"`

### Task 3: Data export

**Files:**
- Create: `src/thelist/accounts/tasks.py`, `templates/accounts/_export.html`, migration
- Modify: `accounts/models.py`, `accounts/gdpr.py`, `accounts/views.py`, `accounts/urls.py`, `templates/accounts/settings.html`
- Test: `tests/accounts/test_export.py`

**Interfaces:**
- Produces:
  - `DataExport` fields:
    - `user` (FK CASCADE, `related_name="exports"`), `status` (`pending|ready|failed`), `payload` (JSONField, null);
    - `created_at`, `ready_at` (null), `expires_at` (set to created + 7 days).
  - `build_export(user: User) -> dict[str, Any]` with top-level keys:
    - `"generated_at"`, `"profile"` (email, display_name, date_joined, last_login, `email_addresses: [{email, verified, primary}]`);
    - `"sign_in_methods"`: providers as `{provider, uid, date_joined}`, passkeys as `{type, name, created_at, last_used_at}`;
    - `"policy_acceptances"`, `"lists"` (each with `title, description, visibility, created_at, updated_at, url, items: [{position, tmdb_id, title, note, poster: file_path|null, added_at}]`);
    - `"reports_made"` (from Task 5; until then an empty list, with the key present).
  - Tasks:
    - `accounts.export_data(export_id: int)`: fills `payload`, sets `ready` and `ready_at`. On an exception it sets `failed` and re-raises. A missing row is a no-op.
    - `accounts.prune_exports`: periodic `0 * * * *`, deletes rows past `expires_at`.
  - Routes:
    - `POST /accounts/export/` (`accounts:export_start`): rate-limited by a new `SiteSetting` `ratelimit.export` (default `"3/h"`). Creates a row and defers the job on commit. Responds with the `_export.html` partial.
    - `GET /accounts/export/status/` (`accounts:export_status`): the latest export's partial, which polls `every 3s` while pending.
    - `GET /accounts/export/<int:pk>/download/` (`accounts:export_download`): owner only, `ready` and unexpired, else 404. Returns `application/json` with `Content-Disposition: attachment; filename="thelist-export-YYYY-MM-DD.json"` and `Cache-Control: private, no-store`.

- [ ] **Step 1: Write the failing tests**
  - `test_export_contains_own_data`.
  - `test_export_has_no_secrets` **(Review Focus 3)**:
    - The user has TOTP and recovery-code authenticators and a `SocialToken`.
    - The serialized JSON contains none of: the authenticator `data` secrets, the token string, `"password"` or `"session"`.
  - `test_export_excludes_other_users`.
  - `test_export_flow_pending_then_ready` (procrastinate in-memory app, run the job).
  - `test_download_owner_only_and_expiry` **(Review Focus 3)**: another user gets 404; after `expires_at` the owner also gets 404.
  - `test_prune_exports_deletes_expired`.
  - `test_export_rate_limited`.
  - `test_jobs_for_deleted_user_or_list_are_noops` (from Task 2).
- [ ] **Step 2:** `uv run pytest -q tests/accounts/test_export.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: download-my-data export"`

### Task 4: Moderation rules: hidden lists and suspended users

**Files:**
- Create: `src/thelist/lists/moderation.py`, migrations (accounts, lists), `templates/accounts/suspended_email.txt`
- Modify:
  - `accounts/models.py` (`suspended_at`, `suspension_reason`, `is_suspended` property);
  - `lists/models.py` (`hidden_at`, `hidden_reason`);
  - `lists/access.py`, `lists/tasks.py` (use `can_have_preview`);
  - `accounts/middleware.py` (`SuspendedUserMiddleware`, added to `MIDDLEWARE` after `PolicyGateMiddleware`);
  - `settings.py` (`SITE_URL` env, default `https://thelist.movie`);
  - `lists/templates/lists/detail.html` (owner notice).
- Test: `tests/lists/test_moderation.py`

**Interfaces:**
- Produces:
  - `access.can_have_preview(lst) -> bool`: not private, not hidden, and owner not suspended.
  - `access.public_lists()` also excludes hidden lists and suspended owners.
  - `get_list_by_short_id` and `get_list_by_token` give non-owners a 404 for hidden lists and suspended owners.
  - In `moderation.py`:
    - `hide_list(lst: MovieList, reason: str) -> None`: sets the fields, calls `delete_og`, and resolves open reports as `hidden` (once Task 5 adds reports; until then it just sets the fields and deletes the OG).
    - `unhide_list(lst) -> None`: clears the fields and calls `queue_og`.
    - `suspend_user(user, reason: str) -> None`: sets the fields, calls `delete_og` for all their lists, and sends an email on commit. Subject: "Your thelist.movie account has been suspended". The body (from the template) has the reason, `SITE_URL + reverse("accounts:settings")`, and the note that they can still download or delete their data.
    - `unsuspend_user(user) -> None`: clears the fields, calls `queue_og` for their non-private lists, and sends the email "Your thelist.movie account has been restored".
  - `SuspendedUserMiddleware`:
    - Allowed for a suspended user: `/accounts/` (settings), `/accounts/export…`, `/accounts/delete/`, `/accounts/logout/`, allauth reauthentication, `/privacy/`, `/terms/`, `/about/`, `/static/`, `/media/`, `/healthz`, `/readyz`.
    - Anything else redirects to `accounts:settings`, or for HTMX gets a 403 with `HX-Redirect`.
    - The settings page shows a suspension notice with the reason.

- [ ] **Step 1: Write the failing tests**
  - `test_hidden_list_404_for_others_notice_for_owner`.
  - `test_hidden_list_out_of_sitemap_home_profile_movie_page`.
  - `test_hide_deletes_og_and_render_skips_hidden`.
  - `test_unhide_restores_and_queues_og`.
  - `test_suspended_user_lists_invisible_everywhere` **(Review Focus 2)**:
    - The user has a public, an unlisted and a private list.
    - Anonymous and other users get 404 for `/l/` and `/u/`.
    - Sitemap, home, profile and the movie page show none of them.
    - OG files are deleted.
  - `test_suspended_user_reaches_only_settings_export_delete` **(Review Focus 2)**: `/`, `/lists/new/`, the editor, every item endpoint (with HX headers) and `/movies/search/` are refused; settings, export and delete work.
  - `test_suspend_and_restore_send_email` (uses `mailoutbox` with `django_capture_on_commit_callbacks(execute=True)`, run through the mail task).
  - `test_unsuspend_restores_lists`.
- [ ] **Step 2:** `uv run pytest -q tests/lists/test_moderation.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Expected: PASS; full suite green (the Phase 4 privacy tests must still pass unchanged).
- [ ] **Step 5:** `git commit -m "feat: hidden lists and suspended users"`

### Task 5: Reports and the moderation queue

**Files:**
- Create: migration, `lists/templates/lists/_report.html`
- Modify: `lists/models.py` (`Report`), `lists/views.py` (`report`), `lists/urls.py`, `lists/templates/lists/detail.html`, `lists/admin.py`, `accounts/admin.py` (suspend/unsuspend actions), `core/site_settings.py` (`ratelimit.report: "5/h"`), `accounts/gdpr.py` (`reports_made`), `lists/moderation.py` (resolve reports)
- Test: `tests/lists/test_reports.py`

**Interfaces:**
- Produces:
  - `Report` fields:
    - `list` (FK CASCADE, `related_name="reports"`), `reporter` (FK User, SET_NULL, null);
    - `reason` (`spam | offensive | illegal | other`), `details` (max 500, blank);
    - `created_at`, `resolved_at` (null), `resolution` (`"" | hidden | dismissed`).
    - Unique open report per `(list, reporter)`: a `UniqueConstraint` with `condition=Q(resolved_at__isnull=True)`.
  - `POST /l/<slug>-<short_id>/report/` (`lists:report`):
    - login required; rate-limited `report`;
    - only for public, visible lists, and not by the owner (404 otherwise);
    - a duplicate open report creates nothing new and still thanks the user;
    - responds with the HTMX partial "Thanks, a moderator will look at it."
  - Detail page: a "Report" `<details>` disclosure with the reason radios and details, for signed-in non-owners on public lists.
  - Admin:
    - `ReportAdmin`: list_display `list title, reason, created_at, resolved_at`; filter `resolved` (open by default); actions "Hide reported lists" (calls `hide_list` with the report reason) and "Dismiss".
    - `MovieListAdmin`: actions "Hide" (reason "Hidden by moderator") and "Unhide"; a `hidden` list filter.
    - The changelist shows `(private list)` instead of the title for private lists, and search never matches private titles (a deferred Phase 4 minor that fits here, spec §4).
    - `UserAdmin`: actions "Suspend" and "Unsuspend" (reason "Suspended by moderator"); `suspended` filter.
    - Every action is logged with `ModelAdmin.log_change`.

- [ ] **Step 1: Write the failing tests**
  - `test_report_creates_open_report`.
  - `test_report_duplicate_is_idempotent`.
  - `test_report_rules` (anonymous: login redirect; owner, private, unlisted or hidden list: 404).
  - `test_report_rate_limited`.
  - `test_admin_hide_from_report_resolves_all_open_reports`.
  - `test_admin_dismiss`.
  - `test_admin_suspend_action_calls_suspend_user`.
  - `test_admin_changelist_masks_private_titles`.
  - `test_export_includes_reports_made`.
  - `test_report_survives_reporter_deletion` (reporter becomes null).
- [ ] **Step 2:** `uv run pytest -q tests/lists/test_reports.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: list reports and moderation queue"`

### Task 6: Metrics collection, rollups, retention and IP truncation

**Files:**
- Create: `src/thelist/core/{ips,metrics}.py`, migration
- Modify:
  - `core/models.py` (`MetricRollup`, `MetricFlush`), `core/tasks.py` (`rollup_metrics`, `prune_metrics`);
  - `catalog/tasks.py` (`prune_tmdb_calls` keeps 2 days);
  - `settings.py` (middleware first after `SecurityMiddleware`);
  - `core/ratelimit.py` (`_warn_untrusted` logs `truncate_ip(remote)`).
- Test: `tests/core/test_metrics.py`, `tests/core/test_ips.py`

**Interfaces:**
- Produces:
  - `truncate_ip(ip: str) -> str`: `"203.0.113.77" → "203.0.113.0"` and `"2001:db8:1:2::5" → "2001:db8:1::"`. Invalid input gives `""`.
  - `MetricRollup` fields:
    - `kind` (`request|tmdb`), `minute` (DateTimeField, truncated to the minute, UTC);
    - `key` (max 100: the URL pattern name, or `"unmatched"`, or the TMDB endpoint), `method` (max 10, blank);
    - `count`, `errors` (5xx or network error), `status_4xx`, `status_429`, `retries`, `p50_ms`, `p95_ms`, `p99_ms`.
    - Unique `(kind, minute, key, method)`; index `(kind, minute)`.
  - `RequestMetricsMiddleware`:
    - Times each request.
    - Skips `/static/`, `/media/`, `/healthz` and `/readyz`.
    - The key is `request.resolver_match.view_name` (`"unmatched"` if none).
    - Calls `record(key, method, status, ms)`, which `RPUSH`es `"key|method|status|ms"` to `metrics:req:<YYYYMMDDHHMM>` with expiry 3600 s.
    - Any Valkey error is swallowed and logged at most once a minute.
  - `percentiles(values: list[int]) -> tuple[int, int, int]`: nearest-rank p50/p95/p99, `(0, 0, 0)` when empty.
  - `MetricFlush` has `minute` (unique). It marks a request minute already rolled up.
  - `core.rollup_metrics`: periodic `* * * * *`, with `queueing_lock`.
    - Requests: for each `metrics:req:<minute>` or `metrics:req:processing:<minute>` key older than the current minute:
      - If a `MetricFlush` exists for that minute, delete the key and move on.
      - Otherwise `RENAME` it to the processing name (if it isn't already).
      - Aggregate it, then in one transaction create the rollup rows and the `MetricFlush` marker.
      - Delete the processing key.
      - A crash before the commit re-processes the minute; a crash after it only leaves a key that the marker makes the next run delete.
    - TMDB: recompute rollups from `TmdbCall` rows for every minute from 2 days ago up to the current minute minus 1 that has calls, using `update_or_create`. This is idempotent because it recomputes from the source rows.
  - `core.prune_metrics`: periodic `50 4 * * *`, deletes `MetricRollup` and `MetricFlush` rows older than 90 days.

- [ ] **Step 1: Write the failing tests**
  - `test_truncate_ip` (IPv4, IPv6, IPv4-mapped IPv6, invalid).
  - `test_ratelimit_warning_logs_truncated_ip` (caplog).
  - `test_middleware_records_route_name_not_path` **(Review Focus 4)**: 50 different `/l/<slug>-<id>/` URLs give one key `lists:detail`.
  - `test_middleware_skips_static_and_health`.
  - `test_middleware_fails_open_when_valkey_down` **(Review Focus 4)**: patch the client to raise; the response is 200 and one warning is logged.
  - `test_percentiles_nearest_rank` (`[1..100]` gives `(50, 95, 99)`; `[]` gives zeros).
  - `test_rollup_requests_and_idempotent` **(Review Focus 4)**: record 3 requests in a past minute (1 of them 500), run the rollup twice, and get exactly one row with count 3 and errors 1.
  - `test_rollup_crash_mid_flush_no_double_count` **(Review Focus 4)**: leave a `processing` key with an existing `MetricFlush`; the rollup deletes it without adding.
  - `test_rollup_tmdb_from_calls` (statuses 200/404/429/500 and retries are counted).
  - `test_metrics_have_no_user_or_ip` (the stored rollup fields contain only key, method and numbers).
  - `test_prune_metrics_90_days`.
  - `test_prune_tmdb_calls_keeps_2_days`.
- [ ] **Step 2:** `uv run pytest -q tests/core/test_metrics.py tests/core/test_ips.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: request and TMDB metrics with per-minute rollups"`

### Task 7: Encrypted nightly backups

**Files:**
- Create:
  - `docker/backup/{Dockerfile,backup.sh,restore.sh,selftest.sh,crontab,entrypoint.sh}`;
  - `docs/ops/backups.md`;
  - migration and `BackupRun` in `core/models.py`.
- Modify:
  - `compose.yaml` (`backup` service: build `docker/backup`, env_file `.env`, mounts `media:/data/media:ro`, depends on postgres);
  - `.env.example` (`RESTIC_REPOSITORY`, `RESTIC_PASSWORD`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `BACKUP_CRON` default `30 2 * * *`);
  - `.gitlab-ci.yml` (hadolint covers the new Dockerfile; a `backup-selftest` job runs `selftest.sh` with a Postgres service).
- Test: `tests/core/test_backup_run.py` (the model), `docker/backup/selftest.sh` (end to end)

**Interfaces:**
- Produces:
  - `BackupRun` (table `core_backuprun`):
    - `started_at`, `finished_at` (null), `status` (`running|success|failed`), `db_bytes` (BigInteger, null), `message` (TextField, blank).
    - `BackupRun.last_success() -> BackupRun | None`.
  - `backup.sh`:
    1. `psql` inserts a `running` row, `RETURNING id`.
    2. `restic cat config || restic init`.
    3. `pg_dump -Fc "$DATABASE_URL" | restic backup --stdin --stdin-filename db.dump --tag db`.
    4. `restic backup /data/media --tag media`.
    5. `restic forget --keep-daily 30 --prune --tag db,media`.
    6. Update the row to `success` with `db_bytes`, or on any failure (`set -euo pipefail` with a `trap`) to `failed` with the last 2000 characters of stderr.
    - The exit code is non-zero on failure.
  - `restore.sh [snapshot]`:
    - Defaults to `latest`.
    - `restic dump <snap> db.dump --tag db | pg_restore --clean --if-exists --no-owner -d "$RESTORE_DATABASE_URL"`, then `restic restore <snap> --tag media --target /`.
    - Refuses to run unless `RESTORE_CONFIRM=yes`.
  - `selftest.sh`:
    - Uses a temporary local repo (`RESTIC_REPOSITORY=/tmp/selftest-repo`).
    - Seeds a row in a `selftest` table, runs `backup.sh`, drops the table, runs `restore.sh` into the same database, and asserts the row is back.
    - Runs `backup.sh` again with `RESTIC_REPOSITORY=s3:http://127.0.0.1:1/x` and asserts the newest `core_backuprun` row is `failed` with a message **(Review Focus 5)**.
    - Asserts `restic snapshots --tag db` still lists at least 1 snapshot after `forget` **(Review Focus 5)**.
  - The image is `postgres:19-alpine` plus `apk add restic`, and runs `crond -f` with `BACKUP_CRON`.

- [ ] **Step 1: Write the failing tests**
  - `test_backup_run_last_success`.
  - `test_backup_table_name_is_stable`: `BackupRun._meta.db_table == "core_backuprun"`.
  - `selftest.sh` as described.
- [ ] **Step 2:** `uv run pytest -q tests/core/test_backup_run.py`. Expected: FAIL. Running `selftest.sh` fails: missing scripts.
- [ ] **Step 3:** Implement. `docs/ops/backups.md` covers:
  - setup (bucket and credentials);
  - storing `RESTIC_PASSWORD` offline: losing it means losing the backups;
  - manual run `docker compose run --rm backup backup.sh`;
  - listing snapshots;
  - full restore onto a fresh host, step by step;
  - restoring one list's data is out of scope.
- [ ] **Step 4: Verify.**
  - The pytest passes.
  - `docker compose build backup && docker compose run --rm -e RESTIC_REPOSITORY=/tmp/r -e RESTIC_PASSWORD=test backup selftest.sh` prints `SELFTEST OK`.
  - The full suite is green.
- [ ] **Step 5:** `git commit -m "feat: encrypted nightly backups with restic and a tested restore"`

### Task 8: Admin dashboards

**Files:**
- Create: `src/thelist/core/{charts,dashboard}.py`, `core/templates/admin/dashboard/{index,requests,tmdb}.html`, `core/templates/admin/index.html` (adds a dashboard link above the app list)
- Modify: `accounts/admin_access.py` (`ThelistAdminSite.get_urls` adds `dashboard/`, `dashboard/requests/` and `dashboard/tmdb/`, all wrapped in `self.admin_view`)
- Test: `tests/core/test_dashboard.py`

**Interfaces:**
- Consumes:
  - `MetricRollup`, `BackupRun.last_success()`;
  - `TokenBucket.headroom()` (Phase 3);
  - `HEARTBEAT_KEY` (`core.tasks`);
  - procrastinate's `ProcrastinateJob` model, `Movie.tmdb_missing`, `Report`.
- Produces:
  - `line_chart_svg(series: dict[str, list[tuple[datetime, float]]], *, height: int = 160, width: int = 640, unit: str = "") -> str`:
    - Returns a self-contained `<svg>` with polylines, axis labels (min and max on y, first and last time on x) and a `<title>` per series.
    - No inline `style` attributes, only `class`, so it is CSP-safe.
    - With no data it returns an SVG with the text "No data".
  - `bucketed(kind, range_key, key=None) -> list[dict]`:
    - Ranges: `24h` uses 15-minute buckets, `7d` 2-hour buckets, `30d` 6-hour buckets, all via Postgres `date_bin`.
    - Per bucket: summed count/errors/4xx/429/retries; p50/p95/p99 as the **count-weighted mean** of the minute values (an approximation, noted in the page footer).
  - `/admin/dashboard/` cards, each with a status colour:
    - worker heartbeat age (red if > 15 min);
    - TMDB token headroom;
    - refresh backlog (movies past their refresh interval);
    - failed jobs in the last 24 h (linking to the procrastinate job admin filtered by `failed`);
    - flagged movies (`tmdb_missing`, linking to the Movie admin filter);
    - open reports (linking to the Report admin);
    - last successful backup (red if none or > 26 h, with the newest failure message) **(Review Focus 5)**.
  - `/admin/dashboard/requests/?range=24h|7d|30d`: request-rate, error-rate and p95 charts, plus a top-20 routes table by count with error % and p95.
  - `/admin/dashboard/tmdb/?range=…`: the same for TMDB, plus 429 and retries.

- [ ] **Step 1: Write the failing tests**
  - `test_dashboards_404_for_non_admins` (anonymous user, regular user, allowlisted user without MFA).
  - `test_dashboard_cards`: seed a heartbeat, a failed job, a flagged movie, an open report and a backup 30 h old; assert the counts and that the backup card has the `status-bad` class.
  - `test_backup_card_ok_when_recent`.
  - `test_requests_dashboard_ranges` (seeded rollups give the expected bucket counts for each range; invalid range falls back to `24h`).
  - `test_weighted_percentiles`.
  - `test_chart_svg_no_inline_style_and_empty_state`.
  - `test_tmdb_dashboard_shows_429_and_retries`.
- [ ] **Step 2:** `uv run pytest -q tests/core/test_dashboard.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Expected: PASS; full suite green.
- [ ] **Step 5:** `git commit -m "feat: admin dashboards for requests, TMDB, jobs, moderation and backups"`

### Task 9: Optional error tracking, registry, docs and verification

**Files:**
- Modify: `pyproject.toml`/`uv.lock` (`sentry-sdk[django]==3.0.2`), `settings.py`, `core/third_party.py` (restic, sentry-sdk), `.env.example` (`SENTRY_DSN`, `SENTRY_ENVIRONMENT`, `SENTRY_TRACES_SAMPLE_RATE` default `0`), `README.md`
- Test: `tests/test_sentry.py`, `tests/test_pages.py`

**Interfaces:**
- Produces: when `SENTRY_DSN` is set, `sentry_sdk.init(dsn, environment, traces_sample_rate, send_default_pii=False, before_send=scrub)`, where `scrub` drops `request.cookies`, `request.headers.Cookie` and `Authorization`, and `user` other than `id`. Unset means no init.

- [ ] **Step 1: Write the failing tests**
  - `test_sentry_off_without_dsn` (`load_settings` subprocess; `sentry_sdk.get_client().is_active()` is False).
  - `test_sentry_on_with_dsn_and_no_pii` (client options: `send_default_pii` False).
  - `test_scrub_removes_cookies_and_auth`.
  - `test_third_party_includes_restic_and_sentry`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement; README gets a "GDPR and moderation" section and a link to `docs/ops/backups.md`.
- [ ] **Step 4: Verify.**
  - `uv run pytest -q`, `uv run pre-commit run --all-files` and `uv tree --outdated` are clean.
  - Rebuild the LAN stack and check:
    - the privacy page shows the new version and the demo user is prompted to re-accept;
    - an export downloads;
    - hiding "Matrix marathon" from the admin shell makes it 404 anonymously, deletes its OG file and drops it from the sitemap;
    - unhiding restores it;
    - `/admin/dashboard/` renders with non-zero request counts after a minute;
    - `docker compose run --rm backup selftest.sh` prints `SELFTEST OK`;
    - deleting the demo account removes it and its lists.
- [ ] **Step 5:** `git commit -m "feat: optional error tracking; docs"`
