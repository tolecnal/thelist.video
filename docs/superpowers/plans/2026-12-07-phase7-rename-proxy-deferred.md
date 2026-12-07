# Phase 7: thelist.video rename, reverse proxy, deferred items — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename the site to thelist.video, make it work behind Nginx Proxy Manager (NPM) with correct client IPs, show only the configured sign-in providers, document OAuth setup, and fix every deferred finding except Docker secrets.

**Architecture:** Mostly small, independent changes. The proxy chain becomes NPM (public TLS) → Caddy (internal CA, `local_certs`) → app. Caddy trusts NPM's forwarded headers. Django takes the client IP as the rightmost X-Forwarded-For entry that is not a trusted proxy.

**Tech Stack:** Django 6.1, django-allauth 65, Caddy 2, httpx, procrastinate, Renovate, GitLab CI.

**Spec:** `docs/superpowers/specs/2026-12-06-thelist-movie-design.md` (the file keeps its name; it is history).

## Global Constraints

- The domain is `thelist.video`; the dev host is `dev.thelist.video`. No tracked file outside `docs/superpowers/` may contain `thelist.movie`.
- The plans and the spec under `docs/superpowers/` stay unchanged, except for one note at the top of the spec.
- Rate limits must key on the real client IP. A client-sent X-Forwarded-For must never pick its own key.
- Use the latest dependency versions; never print `.env` secret values.
- Pre-commit (ruff E501 at 100 characters, mypy, djlint) must pass on every commit.

## Review Focus

1. A client behind NPM sends its own `X-Forwarded-For: 1.2.3.4`: the rate-limit key must be the client's real address, never `1.2.3.4` (Task 3 test `test_spoofed_left_entries_ignored`).
2. No providers configured, one, or both: the login text names exactly the buttons on the page (Task 2, three tests).
3. An admin allowlist entry's email is edited: the user of the old email loses the staff flags at once (Task 6 `test_allowlist_email_change_resyncs_old_user`).
4. A poster write fails part-way: no `.tmp-*` file is left, and the error still reaches the task (Task 5 `test_failed_write_leaves_no_temp_file`).
5. Poster downloads go to image.tmdb.org without the TMDB bearer token, while API calls still carry it (Task 4 `test_image_requests_carry_no_token`).

---

### Task 1: Rename thelist.movie → thelist.video

**Files:**
- Modify: every tracked file `git grep -l thelist.movie -- ':!docs/superpowers'` lists (settings, templates, emails, `catalog/tmdb.py` user agent, `accounts/admin_access.py`, `.env.example`, `docker/Caddyfile`, `README.md`, `pyproject.toml`, tests).
- Modify: `docs/superpowers/specs/2026-12-06-thelist-movie-design.md` (first line after the title only).
- Test: `tests/test_branding.py` (new).

- [ ] **Step 1: Write the failing test** `test_no_old_domain_outside_history`: run `git ls-files`, skip paths under `docs/superpowers/`, and assert that no file's text contains `thelist.movie`. The failure message lists the offending paths.
- [ ] **Step 2: Run** `uv run pytest tests/test_branding.py -q`. Expected: FAIL, listing about 30 files.
- [ ] **Step 3: Replace** `thelist.movie` with `thelist.video` in those files, including test expectations. Defaults become `SITE_URL=https://thelist.video`, `DEFAULT_FROM_EMAIL="thelist.video <no-reply@thelist.video>"` and `LEGAL_CONTACT_EMAIL=privacy@thelist.video`. Add this line under the spec's title: `> Renamed 2026-12-07: the site is thelist.video. Read thelist.movie below as thelist.video.`
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `chore: rename the site to thelist.video`

### Task 2: Login text names only the configured providers; OAuth setup docs

**Files:**
- Modify: `src/thelist/templates/account/login.html`
- Modify: `README.md` (sign-in section)
- Test: `tests/accounts/test_login_page.py` (new or existing login test module)

**Interfaces:**
- Produces: the template uses `{% load socialaccount %}{% get_providers as socialaccount_providers %}`.

- [ ] **Step 1: Write the failing tests.** Configure providers with `override_settings(SOCIALACCOUNT_PROVIDERS=...)` and GET `/accounts/login/`:
  - `test_login_text_without_providers`: `{}`. The text has "Create an account with a passkey." and no "Google" and no "GitHub".
  - `test_login_text_google_only`: google only. Has "or continue with Google." and no "GitHub".
  - `test_login_text_both`: both. Has "or continue with Google or GitHub."
- [ ] **Step 2: Run.** Expected: the first two FAIL.
- [ ] **Step 3: Implement.** Build the sentence from the provider list, translated as three fixed strings:
  - no providers;
  - one provider (`{{ name }}` placeholder);
  - two providers (`{{ first }} or {{ second }}`).
- [ ] **Step 4: Rewrite the README "Sign-in" section** to cover:
  - **Google:**
    - The OAuth consent screen: audience "External", scopes `openid`, `email` and `profile`. While the app is in "Testing", only the listed test users can sign in. Publish the app for everyone.
    - A client of type "Web application".
    - Redirect URI `https://<host>/accounts/google/login/callback/`. Google requires HTTPS, a public top-level domain and no raw IP; localhost is exempt.
  - **GitHub:** an OAuth App has one callback URL (`https://<host>/accounts/github/login/callback/`), so make one app for dev and one for production.
  - **Both:**
    - Set `*_CLIENT_ID` and `*_CLIENT_SECRET` (or the `_FILE` forms), then `docker compose up -d --force-recreate app`.
    - A provider without a client ID is hidden.
    - No internet exposure is needed: the browser does the redirects, and the server only needs outbound HTTPS.
- [ ] **Step 5: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `fix: login text names only configured providers; document OAuth setup`

### Task 3: Real client IPs behind Nginx Proxy Manager

**Files:**
- Modify: `src/thelist/core/ratelimit.py` (`client_ip`)
- Modify: `docker/Caddyfile`, `compose.yaml` (caddy environment), `.env.example`
- Create: `docs/ops/reverse-proxy.md`; link it from README
- Test: `tests/core/test_ratelimit.py` (or wherever the `client_ip` tests are), `tests/test_ci_config.py`

**Interfaces:**
- Produces: the env var `CADDY_TRUSTED_PROXIES`, a space-separated list of CIDRs. The default is `127.0.0.1/32`, so nothing is trusted in practice.

- [ ] **Step 1: Write the failing tests.** All use `REMOTE_ADDR=172.18.0.5` (Caddy) and `TRUSTED_PROXIES` covering `172.16.0.0/12` and `192.168.126.10/32` (NPM):
  - `test_npm_hop_skipped`: XFF `203.0.113.9, 192.168.126.10` → `203.0.113.9`.
  - `test_spoofed_left_entries_ignored`: XFF `1.2.3.4, 203.0.113.9, 192.168.126.10` → `203.0.113.9`.
  - `test_all_trusted_falls_back_to_leftmost`: XFF `192.168.126.10` → `192.168.126.10`.
  - `test_caddy_trusts_configured_proxies`: the Caddyfile global block contains `trusted_proxies static {$CADDY_TRUSTED_PROXIES:127.0.0.1/32}`, and compose passes `CADDY_TRUSTED_PROXIES`.
- [ ] **Step 2: Run.** Expected: the first two and the Caddy test FAIL.
- [ ] **Step 3: Implement.**
  - `client_ip` walks X-Forwarded-For from the right, skips addresses in `TRUSTED_PROXIES`, and returns the first one that isn't. An unparsable entry ends the walk and returns `REMOTE_ADDR`, as today. If every entry is trusted, it returns the leftmost.
  - The Caddyfile global block gets `servers {` / `trusted_proxies static ...` / `}`.
  - `.env.example` documents both variables for an NPM setup: add NPM's address to `TRUSTED_PROXY_CIDRS`, and set it as `CADDY_TRUSTED_PROXIES`.
- [ ] **Step 4: Write `docs/ops/reverse-proxy.md`:**
  - **NPM proxy host:** domain `dev.thelist.video`; forward scheme `https`, to this machine's IP on port 443; a Let's Encrypt certificate; "Force SSL" on. Upstream verification stays off, because Caddy's internal certificate isn't publicly trusted.
  - **Caddy:** keeps `CADDY_GLOBAL_OPTIONS=local_certs`.
  - **`.env`:** set `SITE_ADDRESS`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` and `SITE_URL` to include the public name, and set both trusted-proxy variables to NPM's address.
  - **Check:** the app log has no "X-Forwarded-For ... ignored" warning.
- [ ] **Step 5: Verify.** Run `uv run pytest -q`, then `docker compose up -d --force-recreate caddy` and `docker compose exec caddy caddy validate --config /etc/caddy/Caddyfile`. Expected: PASS and "Valid configuration". **Commit:** `fix: real client IPs behind a front proxy (NPM)`

### Task 4: TMDB image requests without the API token

**Files:**
- Modify: `src/thelist/catalog/tmdb.py`
- Test: `tests/catalog/test_tmdb.py`

**Interfaces:**
- Produces: `TmdbClient(..., image_http: httpx.Client | None = None)`; `_new_image_http(timeout, transport) -> httpx.Client` has only the `User-Agent` header; `_shared_http` gets a key for the image pool. `image()` uses `self.image_http`.

- [ ] **Step 1: Write the failing test** `test_image_requests_carry_no_token`: with a mock transport, `image("/x.jpg")` sends no `Authorization` header and no `Accept: application/json`, and `movie(1)` still sends `Authorization: Bearer ...`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** In `get_client`, share the image pool per process just like the API pool.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `fix: poster downloads send no TMDB token`

### Task 5: Poster write hardening; search view tidy-up

**Files:**
- Modify: `src/thelist/catalog/images.py` (`_write_atomic`), `src/thelist/catalog/views.py`
- Test: `tests/catalog/test_images.py`

- [ ] **Step 1: Write the failing tests:**
  - `test_failed_write_leaves_no_temp_file`: patch `os.replace` to raise `OSError`. The error propagates, and no `.tmp-*` file is left in the poster directory.
  - `test_write_is_fsynced`: patch `os.fsync` and assert it was called on the temp file.
  - `test_new_poster_dir_uses_upload_dir_permissions`: with `override_settings(FILE_UPLOAD_DIRECTORY_PERMISSIONS=0o750)`, a new `posters/<id>/` directory has mode `0o750`.
- [ ] **Step 2: Run.** Expected: all three FAIL.
- [ ] **Step 3: Implement.**
  - Flush, then `os.fsync` before closing the temp file.
  - `try`/`except BaseException`: unlink the temp file, then re-raise.
  - Create missing directories, then `chmod` each one to the setting when it is not `None` (as `FileSystemStorage` does).
  - In both search views, set `reason = ""` before the `try`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `fix: poster writes clean up, fsync and honour directory permissions`

### Task 6: Admin flags follow every input at once

**Files:**
- Modify: `src/thelist/accounts/signals.py`
- Test: `tests/accounts/test_admin_access.py` (or the existing staff-flag sync tests)

- [ ] **Step 1: Write the failing tests:**
  - `test_allowlist_email_change_resyncs_old_user`: an entry for `a@x` makes user A staff. Change the entry's email to `b@x`: A is no longer staff.
  - `test_email_unverified_drops_flags`: set A's allowlisted `EmailAddress` to `verified=False` and save it. A is not staff.
  - `test_email_deleted_drops_flags`: delete that `EmailAddress`. A is not staff.
  - `test_authenticator_deleted_in_admin_drops_flags`: `Authenticator.objects.filter(user=A).delete()`. A is not staff.
- [ ] **Step 2: Run.** Expected: all four FAIL.
- [ ] **Step 3: Implement.**
  - A `pre_save` handler on `AdminAllowlistEntry` stores the old email on the instance; `post_save` resyncs the users of both the old and the new email.
  - `post_save` and `post_delete` on `EmailAddress` resync `instance.user`.
  - `post_delete` on `allauth.mfa.models.Authenticator` resyncs `instance.user`.
  - Update the module docstring.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. **Commit:** `fix: admin flags follow allowlist, email and authenticator edits at once`

### Task 7: One checksum script for Tailwind and restic; Renovate tidy-up

**Files:**
- Rename: `bin/update_tailwind_checksums.py` → `bin/update_checksums.py`
- Modify: `.gitignore` (the exception), `renovate.json`, `CONTRIBUTING.md`, `tests/test_ci_config.py`

**Interfaces:**
- Produces:
  - `Target` (frozen dataclass): `dockerfile: Path`, `version_arg: str`, `sha_prefix: str`, `sums_url: str`, `assets: dict[str, str]`. Each asset name may contain `{version}`.
  - `TARGETS = {"tailwind": ..., "restic": ...}`.
  - `version(text: str, arg: str) -> str`
  - `update(text: str, sums_text: str, target: Target, version: str) -> str`
  - `main(argv: list[str]) -> None`, which takes one target name.
- Tailwind: assets `X64`/`ARM64`, `sha256sums.txt`, prefix `TAILWIND_SHA256_`.
- restic: `AMD64` → `restic_{version}_linux_amd64.bz2`, `ARM64` → `restic_{version}_linux_arm64.bz2`, `https://github.com/restic/restic/releases/download/v{version}/SHA256SUMS`, prefix `RESTIC_SHA256_`.

- [ ] **Step 1: Update the tests** in `test_ci_config.py`:
  - Point the existing checksum tests at the new module and signatures.
  - Add `test_restic_checksums_updated`: given a fake SHA256SUMS for 0.21.0, both `RESTIC_SHA256_*` ARGs are replaced.
  - Add `test_renovate_runs_checksum_script_for_restic`: the `restic/restic` package rule has `postUpgradeTasks.commands == ["python3 bin/update_checksums.py restic"]` and `fileFilters == ["docker/backup/Dockerfile"]`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement the script and the Renovate rule.**
  - Change the Tailwind command to `... tailwind`.
  - Restore the compact, hand-written `renovate.json` style (short arrays on one line) and drop the manual-checksum wording from the restic manager description.
  - Update the `.gitignore` exception and CONTRIBUTING.
- [ ] **Step 4: Run** `uv run pytest -q`, then `python3 bin/update_checksums.py restic` and `python3 bin/update_checksums.py tailwind`. Expected: PASS, and `git diff docker/` is empty (the checksums are already current). **Commit:** `chore: one checksum updater for Tailwind and restic; tidy renovate.json`
