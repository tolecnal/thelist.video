# thelist.movie Phase 1: Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A deployable, empty-but-real Django site: env-driven settings, health checks, locked auto-migrations, a background worker, base UI shell with About page, small Docker image, Docker Compose stack, and GitLab CI enforcing quality and security gates.

**Architecture:** One Django project (`thelist`, src layout) packaged with uv. The same image runs as `app` (Granian, ASGI) and `worker` (Procrastinate). Caddy fronts the app and serves media. Postgres 19 holds data and the job queue; Valkey is the cache. Tailwind is compiled in a Docker build stage with the standalone CLI, so no Node runs in the final image.

**Tech Stack:** Python 3.15, Django 6.1, psycopg 3, django-environ, Procrastinate 3 (`[django]`), Granian 2, WhiteNoise 6, Tailwind CSS 4 (standalone CLI), HTMX 2, Alpine.js 3, pytest + pytest-django, ruff, djlint, mypy + django-stubs, gitleaks, pip-audit, Trivy, hadolint.

**Spec:** `docs/superpowers/specs/2026-12-06-thelist-movie-design.md`

### Roadmap (separate plans, written when the previous phase lands)

1. **Foundation** (this plan): §5, §7, §16 shell, §17, §18, §19.
2. **Accounts & email**: §8, §8a, §14, admin allowlist part of §13.
3. **TMDB catalog**: §9 Movie/Poster, §10.
4. **Lists & sharing**: §9 lists, §11, §15, §16 interactions.
5. **GDPR, moderation, admin dashboards, backups**: §11 moderation, §12, §13, §19 backups.

## Global Constraints

- **Latest stable versions everywhere** (user requirement: no technical debt from day one). `uv add` without upper bounds, so `pyproject.toml` gets `>=` floors at the current release and `uv.lock` pins exact versions; Docker images, uv, Tailwind, HTMX, Alpine and CI tool images at their newest stable release when the task is done. Re-check with `uv lock --upgrade` and `uv tree --outdated` before the final commit of the phase. Renovate keeps them current afterwards.
- Python `3.15`; base image `python:3.15-slim-trixie`.
- Postgres image `postgres:19-alpine`; Valkey image `valkey/valkey:9.1-alpine`; Caddy image `caddy:2-alpine`.
- Final app image must be under 150 MB (`docker image inspect` size).
- All configuration comes from environment variables or secret files. No secrets in the repo or the DB.
- English UI, all user-facing strings wrapped in `gettext`/`{% translate %}`.
- Only strictly necessary cookies (session, CSRF). No analytics, no third-party scripts from CDNs: HTMX, Alpine.js are vendored under `static/vendor/`.
- About page exact copy: `This product uses the TMDB API but is not endorsed or certified by TMDB.`
- Brief deploy downtime is acceptable; migrations are written expand/contract-style anyway.
- Code formatting: ruff format, line length 100.

## Review Focus

1. **Postgres or Valkey unreachable:** `/readyz` must return 503 within ~2 s, not hang or 500. Test in Task 2.
2. **Two containers start at once:** both run migrations; the advisory lock must serialise them, and the second must not fail. Test in Task 3.
3. **Missing required env var** (`SECRET_KEY`, `DATABASE_URL`) in production mode: startup fails with a clear `ImproperlyConfigured` naming the variable. Test in Task 1.
4. **Behind Caddy over TLS:** Django must treat the request as HTTPS (`X-Forwarded-Proto`), otherwise `SECURE_SSL_REDIRECT` loops. Test in Task 1.
5. **Built image without Node:** compiled Tailwind CSS must exist in the static manifest; a missing build stage would serve an unstyled site silently. Check in Task 6.

---

## File Structure

```
pyproject.toml              # deps, ruff, mypy, pytest config
uv.lock
.python-version             # 3.15
manage.py
src/thelist/
  __init__.py
  settings.py               # single env-driven settings module
  urls.py
  asgi.py
  tasks.py                  # Procrastinate tasks shared app-wide (ping)
  core/                     # Django app: health, pages, migrate_locked
    __init__.py
    apps.py
    views.py                # healthz, readyz, about
    third_party.py          # THIRD_PARTY registry shown on About page
    management/commands/migrate_locked.py
    templates/core/about.html
  templates/base.html
  templates/partials/theme_toggle.html
  static/vendor/htmx.min.js
  static/vendor/alpine.min.js
  static/img/tmdb-logo.svg
assets/css/input.css         # Tailwind entry
tests/
  conftest.py
  test_settings.py
  test_health.py
  test_migrate_locked.py
  test_pages.py
  test_tasks.py
docker/
  Dockerfile
  entrypoint.sh
  Caddyfile
.dockerignore
compose.yaml                # production-like stack
compose.dev.yaml            # dev overrides (bind mount, runserver, DEBUG)
.env.example
.gitlab-ci.yml
.pre-commit-config.yaml
.gitleaks.toml
renovate.json
README.md
CONTRIBUTING.md
```

---

### Task 1: Project skeleton and env-driven settings

**Files:**
- Create: `pyproject.toml`, `.python-version`, `manage.py`, `src/thelist/__init__.py`, `src/thelist/settings.py`, `src/thelist/urls.py`, `src/thelist/asgi.py`, `src/thelist/core/{__init__,apps}.py`, `.env.example`, `.gitignore`, `README.md`
- Test: `tests/conftest.py`, `tests/test_settings.py`

**Interfaces:**
- Produces: `thelist.settings` with these env vars (django-environ): `DJANGO_DEBUG` (bool, default `False`), `SECRET_KEY` (required when not DEBUG), `DATABASE_URL` (required), `CACHE_URL` (default `redis://valkey:6379/0`, backend `django.core.cache.backends.redis.RedisCache`), `ALLOWED_HOSTS` (list, default `[]`), `CSRF_TRUSTED_ORIGINS` (list), `MEDIA_ROOT` (default `/data/media`), `LOG_LEVEL` (default `INFO`). Secret-file support: for any `X`, if `X_FILE` is set, read value from that path.
- Produces: helper `thelist.settings.env_secret(name: str, default: str | None = None) -> str | None`.

- [ ] **Step 1: Init project**

Run: `uv init --package --name thelist --python 3.15 .` then `uv add django "psycopg[binary]" django-environ "procrastinate[django]" granian whitenoise` and `uv add --dev pytest pytest-django ruff djlint mypy django-stubs pre-commit`.
Expected: `uv.lock` created; `uv run python -c "import django; print(django.VERSION)"` prints `(6, 1, …)`.

- [ ] **Step 2: Write failing tests in `tests/test_settings.py`**

Settings are evaluated in a subprocess so env changes are isolated. Helper `load_settings(env: dict) -> subprocess.CompletedProcess` runs `python -c "import django; django.setup()"` with `DJANGO_SETTINGS_MODULE=thelist.settings` and the given env.

```python
def test_missing_secret_key_in_production_fails():
    r = load_settings({"DATABASE_URL": "postgres://u:p@h/db"})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "SECRET_KEY" in r.stderr

def test_missing_database_url_fails():
    r = load_settings({"SECRET_KEY": "x" * 50})
    assert r.returncode != 0 and "DATABASE_URL" in r.stderr

def test_secret_file_is_read(tmp_path):
    f = tmp_path / "sk"; f.write_text("s" * 50 + "\n")
    r = load_settings({"SECRET_KEY_FILE": str(f), "DATABASE_URL": "postgres://u:p@h/db"},
                      code="from django.conf import settings; print(settings.SECRET_KEY)")
    assert r.stdout.strip() == "s" * 50

def test_production_security_flags(settings_prod):  # fixture: loads with DEBUG off
    assert settings_prod["SECURE_PROXY_SSL_HEADER"] == ("HTTP_X_FORWARDED_PROTO", "https")
    assert settings_prod["SECURE_SSL_REDIRECT"] is True
    assert settings_prod["SESSION_COOKIE_SECURE"] is True
    assert settings_prod["CSRF_COOKIE_SECURE"] is True
    assert settings_prod["SECURE_HSTS_SECONDS"] == 31536000
```

Plus in `tests/test_health.py`-style client test (put here): `test_forwarded_https_not_redirected(client, settings)` sets `SECURE_SSL_REDIRECT=True`, GETs `/healthz` with `HTTP_X_FORWARDED_PROTO="https"`, asserts status != 301. (Depends on Task 2's `/healthz`; mark `xfail(strict=True)` until Task 2, remove marker there.)

- [ ] **Step 3: Run tests, verify fail**

Run: `uv run pytest tests/test_settings.py -v`
Expected: FAIL (settings module missing).

- [ ] **Step 4: Implement `src/thelist/settings.py`**

`INSTALLED_APPS` order: django contrib apps, `"procrastinate.contrib.django"`, `"thelist.core"`. Middleware includes `whitenoise.middleware.WhiteNoiseMiddleware` right after `SecurityMiddleware`. `STORAGES["staticfiles"]` = `whitenoise.storage.CompressedManifestStaticFilesStorage`. Templates dir `src/thelist/templates`. `STATICFILES_DIRS = [BASE / "src/thelist/static", BASE / "build/static"]` (Tailwind output goes to `build/static/css/app.css`). JSON logging to stdout via `logging.StreamHandler` with a small JSON formatter. `DATABASES["default"]["CONN_HEALTH_CHECKS"] = True`, `CONN_MAX_AGE = 60`. pytest config in `pyproject.toml`: `DJANGO_SETTINGS_MODULE = "thelist.settings"`, test env `DJANGO_DEBUG=1`, `DATABASE_URL` default `postgres://thelist:thelist@localhost:5432/thelist`.

- [ ] **Step 5: Run tests, verify pass**

Run: `docker run -d --name tl-pg -e POSTGRES_USER=thelist -e POSTGRES_PASSWORD=thelist -p 5432:5432 postgres:19-alpine` (once), then `uv run pytest tests/test_settings.py -v`
Expected: PASS (xfail for the forwarded-https test).

- [ ] **Step 6: Lint and commit**

Run: `uv run ruff format . && uv run ruff check . && uv run mypy src`
Expected: no errors.
```bash
git add -A && git commit -m "feat: django project skeleton with env-driven settings"
```

---

### Task 2: Health endpoints

**Files:**
- Create: `src/thelist/core/views.py`
- Modify: `src/thelist/urls.py`
- Test: `tests/test_health.py`

**Interfaces:**
- Produces: `GET /healthz` returns `200 {"status": "ok"}` with no dependency checks. `GET /readyz` returns `200 {"status": "ok", "db": "ok", "cache": "ok"}` or `503` with the failing component set to `"error"`. Both exempt from `SECURE_SSL_REDIRECT` (`SECURE_REDIRECT_EXEMPT = [r"^healthz$", r"^readyz$"]`) so container health checks over plain HTTP work.

- [ ] **Step 1: Write failing tests**

```python
def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}

@pytest.mark.django_db
def test_readyz_ok(client):
    assert client.get("/readyz").json() == {"status": "ok", "db": "ok", "cache": "ok"}

def test_readyz_db_down(client, monkeypatch):
    monkeypatch.setattr("thelist.core.views._check_db", lambda: False)
    r = client.get("/readyz")
    assert r.status_code == 503 and r.json()["db"] == "error"

def test_readyz_cache_down_is_fast(client, settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache",
                                   "LOCATION": "redis://10.255.255.1:6379/0",
                                   "OPTIONS": {"socket_connect_timeout": 1, "socket_timeout": 1}}}
    t = time.monotonic(); r = client.get("/readyz")
    assert r.status_code == 503 and r.json()["cache"] == "error"
    assert time.monotonic() - t < 2.5
```

Remove the `xfail` marker from Task 1's forwarded-https test.

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/test_health.py -v` — Expected: FAIL (404).

- [ ] **Step 3: Implement `healthz`, `readyz`, `_check_db() -> bool`, `_check_cache() -> bool`**

`_check_db` runs `SELECT 1` with `SET LOCAL statement_timeout = '1500ms'` inside `transaction.atomic()`; any exception → `False`. `_check_cache` does `cache.set("readyz", 1, 5)` + `get`; any exception → `False`. Production `CACHES` OPTIONS set `socket_connect_timeout=1`, `socket_timeout=1`.

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests -v` — Expected: PASS (all, incl. the forwarded-https test). Needs Valkey: `docker run -d --name tl-vk -p 6379:6379 valkey/valkey:9.1-alpine`.

- [ ] **Step 5: Commit** — `git commit -am "feat: liveness and readiness endpoints"`

---

### Task 3: Migrations under an advisory lock

**Files:**
- Create: `src/thelist/core/management/__init__.py`, `src/thelist/core/management/commands/__init__.py`, `src/thelist/core/management/commands/migrate_locked.py`
- Test: `tests/test_migrate_locked.py`

**Interfaces:**
- Produces: `python manage.py migrate_locked [--timeout SECONDS]` (default 300). Takes `pg_advisory_lock(MIGRATE_LOCK_ID)` where `MIGRATE_LOCK_ID = 7_301_042` (module constant), runs `call_command("migrate", interactive=False)`, releases the lock in `finally`. If the lock is not acquired within the timeout (poll `pg_try_advisory_lock` every 1 s), raises `CommandError("could not acquire migration lock")`.

- [ ] **Step 1: Write failing tests** (`@pytest.mark.django_db(transaction=True)`)

```python
def test_runs_migrate_and_releases_lock(mocker):
    m = mocker.patch("thelist.core.management.commands.migrate_locked.call_command")
    call_command("migrate_locked")
    m.assert_called_once_with("migrate", interactive=False)
    assert _lock_is_free()  # helper: new psycopg connection, pg_try_advisory_lock then unlock

def test_waits_for_lock_then_times_out(mocker):
    with _hold_lock_in_other_connection():
        with pytest.raises(CommandError, match="could not acquire migration lock"):
            call_command("migrate_locked", timeout=2)

def test_second_runner_proceeds_after_first_releases(mocker):
    mocker.patch("thelist.core.management.commands.migrate_locked.call_command")
    with _hold_lock_in_other_connection(release_after=1.5):
        call_command("migrate_locked", timeout=5)   # must not raise
```

Add `pytest-mock` as dev dependency.

- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/test_migrate_locked.py -v` — Expected: FAIL (unknown command).
- [ ] **Step 3: Implement the command** as specified in Interfaces. Use a dedicated connection (`connection.cursor()`) and session-level lock, not a transaction-level one.
- [ ] **Step 4: Run, verify pass** — same command — Expected: PASS.
- [ ] **Step 5: Add CI guard for missing migrations** — document in README: `uv run python manage.py makemigrations --check --dry-run` must exit 0. Run it now. Expected: `No changes detected`.
- [ ] **Step 6: Commit** — `git commit -am "feat: migrate_locked command serialises concurrent migrations"`

---

### Task 4: Background worker wiring

**Files:**
- Create: `src/thelist/tasks.py`
- Test: `tests/test_tasks.py`

**Interfaces:**
- Produces: Procrastinate app via `procrastinate.contrib.django.app`; task `thelist.tasks.ping() -> str` returning `"pong"`, plus a periodic task `heartbeat` (`@app.periodic(cron="*/5 * * * *")`) that writes `cache.set("worker:heartbeat", <iso timestamp>, 900)`. Worker started with `python manage.py procrastinate worker`. Later phases register their tasks in their own app's `tasks.py` the same way.
- Produces: `/readyz` is unchanged; admin dashboards (Phase 5) read `worker:heartbeat`.

- [ ] **Step 1: Write failing tests** using the in-memory connector fixture (`procrastinate.testing.InMemoryConnector` + `procrastinate_app.current_app.replace_connector`):

```python
def test_ping_job_runs(app):
    ping.defer()
    app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)
    assert [j["status"] for j in app.connector.jobs.values()] == ["succeeded"]

def test_heartbeat_sets_cache(app):
    heartbeat(timestamp=1_700_000_000)
    assert cache.get("worker:heartbeat").startswith("2023-11-14")
```

- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/test_tasks.py -v` — Expected: FAIL (import error).
- [ ] **Step 3: Implement `ping` and `heartbeat(timestamp: int)`** in `src/thelist/tasks.py`. Procrastinate periodic tasks receive `timestamp`.
- [ ] **Step 4: Run migrations for Procrastinate's tables and tests** — `uv run python manage.py migrate_locked && uv run pytest -v` — Expected: PASS.
- [ ] **Step 5: Commit** — `git commit -am "feat: procrastinate worker with heartbeat task"`

---

### Task 5: Base UI shell, security headers and About page

**Files:**
- Create: `assets/css/input.css`, `src/thelist/templates/base.html`, `src/thelist/templates/partials/theme_toggle.html`, `src/thelist/core/templates/core/about.html`, `src/thelist/core/third_party.py`, `src/thelist/static/vendor/htmx.min.js`, `src/thelist/static/vendor/alpine.min.js`, `src/thelist/static/img/tmdb-logo.svg`
- Modify: `src/thelist/core/views.py`, `src/thelist/urls.py`, `src/thelist/settings.py`
- Test: `tests/test_pages.py`

**Interfaces:**
- Produces: `base.html` blocks: `title`, `meta` (for OG tags in Phase 4), `content`, `scripts`. Header with site name + nav slot; footer with links to About, Privacy (`/privacy/`, placeholder 200 page until Phase 5), Terms (`/terms/`, placeholder), and the TMDB attribution line.
- Produces: `thelist.core.third_party.THIRD_PARTY: list[ThirdParty]`, where `ThirdParty` is a frozen dataclass `(name: str, url: str, licence: str, purpose: str)`. Later phases append entries here when they add a dependency or service (e.g. django-allauth, Pillow, the mail provider).
- Produces: `GET /about/` renders `THIRD_PARTY` as a table, the TMDB logo, and the exact not-endorsed sentence.
- Produces: CSP via Django 6's built-in `django.middleware.csp.ContentSecurityPolicyMiddleware` with `SECURE_CSP = {"default-src": [CSP.SELF], "img-src": [CSP.SELF, "data:"], "script-src": [CSP.SELF, CSP.NONCE], "style-src": [CSP.SELF], "frame-ancestors": [CSP.NONE], "form-action": [CSP.SELF], "base-uri": [CSP.SELF]}`. (`from django.utils.csp import CSP`; add `django.template.context_processors.csp` to `TEMPLATES` so templates get `csp_nonce`.) Alpine.js must use its CSP build (`@alpinejs/csp`) because the standard build needs `unsafe-eval`.

- [ ] **Step 1: Write failing tests**

```python
TMDB_NOTICE = "This product uses the TMDB API but is not endorsed or certified by TMDB."

def test_about_has_tmdb_notice_and_logo(client):
    html = client.get("/about/").content.decode()
    assert TMDB_NOTICE in html
    assert "img/tmdb-logo" in html

def test_about_lists_every_third_party(client):
    html = client.get("/about/").content.decode()
    for tp in THIRD_PARTY:
        assert tp.name in html and tp.url in html and tp.licence in html

def test_third_party_registry_covers_core_stack():
    names = {tp.name for tp in THIRD_PARTY}
    assert {"Django", "PostgreSQL", "Valkey", "Caddy", "HTMX", "Alpine.js", "Tailwind CSS",
            "Procrastinate", "Granian", "WhiteNoise", "TMDB"} <= names

def test_csp_header_present(client):
    csp = client.get("/about/").headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp

def test_only_necessary_cookies_on_anonymous_page(client):
    r = client.get("/about/")
    assert set(r.cookies) <= {"csrftoken", "sessionid"}

def test_no_external_script_sources(client):
    html = client.get("/about/").content.decode()
    assert not re.search(r'<script[^>]+src="https?://', html)
```

- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/test_pages.py -v` — Expected: FAIL (404).
- [ ] **Step 3: Vendor front-end assets.** Download pinned HTMX 2.x and `@alpinejs/csp` 3.x minified builds into `static/vendor/`. Record versions in `THIRD_PARTY`. Get the TMDB logo from TMDB's official logos/attribution page (one of the approved logos, unmodified) into `static/img/tmdb-logo.svg`.
- [ ] **Step 4: Write `assets/css/input.css`** (`@import "tailwindcss";` plus `@custom-variant dark` keyed to `[data-theme="dark"]`) and the templates. Theme: an inline nonce'd script in `<head>` sets `data-theme` from `localStorage` or `prefers-color-scheme` (avoids a flash); `theme_toggle.html` is an Alpine component that flips and persists it. `localStorage` is not a cookie, so it is within the cookie rule. Mobile-first header/footer layout.
- [ ] **Step 5: Implement `about` view, `THIRD_PARTY`, placeholder `privacy`/`terms` views, CSP settings.**
- [ ] **Step 6: Build CSS locally and run tests**

Run: `curl -sLo bin/tailwindcss https://github.com/tailwindlabs/tailwindcss/releases/download/v4.3.5/tailwindcss-linux-x64 && chmod +x bin/tailwindcss && bin/tailwindcss -i assets/css/input.css -o build/static/css/app.css --minify && uv run pytest -v` (add `bin/` and `build/` to `.gitignore`).
Expected: PASS. Then `uv run python manage.py runserver` and open `/about/`: styled page, theme toggle works, no CSP errors in the browser console.

- [ ] **Step 7: Commit** — `git add -A && git commit -m "feat: base layout, CSP, theme toggle and about page"`

---

### Task 6: Docker image and Compose stack

**Files:**
- Create: `docker/Dockerfile`, `docker/entrypoint.sh`, `docker/Caddyfile`, `.dockerignore`, `compose.yaml`, `compose.dev.yaml`
- Modify: `README.md` (run instructions), `.env.example`

**Interfaces:**
- Produces: image entrypoint accepting one role argument: `app` (runs `migrate_locked` then `granian --interface asgi --host 0.0.0.0 --port 8000 --workers ${WEB_WORKERS:-2} thelist.asgi:application`), `worker` (`python manage.py procrastinate worker`), or `manage <args>` (passes through to `manage.py`). Runs as non-root user `app` (uid 10001).
- Produces: Compose services `app`, `worker`, `postgres`, `valkey`, `caddy`; named volumes `pgdata`, `media`, `caddy_data`; `media` mounted at `/data/media` in app, worker, and read-only in caddy. Postgres and Valkey not published to the host in `compose.yaml`. Secrets via `env_file: .env` and/or Docker secrets using the `*_FILE` convention from Task 1.

- [ ] **Step 1: Write `docker/Dockerfile`** with three stages:
  1. `css`: `debian:trixie-slim` (or `alpine`) + pinned `tailwindcss` v4.3.5 standalone binary; copy `assets/` and `src/thelist/templates` + app templates (Tailwind scans them for classes); output `build/static/css/app.css --minify`.
  2. `build`: `python:3.15-slim-trixie` + `uv` (copied from `ghcr.io/astral-sh/uv` image, pinned); `UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy`; `uv sync --locked --no-dev --no-editable` with a cache mount, deps layer before source layer; copy CSS from stage 1; run `collectstatic --noinput` with a throwaway `SECRET_KEY` and `DATABASE_URL`.
  3. `runtime`: `python:3.15-slim-trixie`; copy only `/app/.venv`, `manage.py`, `staticfiles/`, `entrypoint.sh`; create user `app`; `HEALTHCHECK` on `http://127.0.0.1:8000/healthz` using Python's `urllib` (no curl in the image); `ENTRYPOINT ["/app/entrypoint.sh"]`, `CMD ["app"]`.
- [ ] **Step 2: Write `docker/Caddyfile`**: site address from `{$SITE_ADDRESS}` (`:80` in dev, `thelist.movie` in prod); `encode zstd gzip`; `handle_path /media/*` → `root * /data/media` + `file_server` + `header Cache-Control "public, max-age=31536000, immutable"`; everything else `reverse_proxy app:8000`; drop client-sent `X-Forwarded-*` headers (Caddy sets its own by default).
- [ ] **Step 3: Write `compose.yaml` and `compose.dev.yaml`** per Interfaces. `postgres` healthcheck `pg_isready`; `app` and `worker` `depends_on` postgres/valkey `condition: service_healthy`. Dev override: bind-mount `src/`, `DJANGO_DEBUG=1`, publish 5432/6379 locally, `runserver` instead of granian.
- [ ] **Step 4: Build and check size**

Run: `docker build -f docker/Dockerfile -t thelist:dev . && docker image inspect thelist:dev --format '{{.Size}}'`
Expected: under `157286400` (150 MB).

- [ ] **Step 5: Check compiled CSS is in the image (Review Focus 5)**

Run: `docker run --rm --entrypoint python thelist:dev -c "import json;m=json.load(open('/app/staticfiles/staticfiles.json'));assert 'css/app.css' in m['paths'];print('ok')"`
Expected: `ok`.

- [ ] **Step 6: Bring the stack up and smoke-test**

Run: `cp .env.example .env && docker compose up -d --wait && curl -fsS localhost/readyz && curl -fsS localhost/about/ | grep -c "not endorsed"`
Expected: `{"status": "ok", "db": "ok", "cache": "ok"}` and `1`.

- [ ] **Step 7: Concurrent migration check (Review Focus 2)**

Run: `docker compose up -d --scale app=2 --force-recreate app && docker compose logs app | grep -i -E "migrat|error"`
Expected: no errors. One replica applies or skips migrations, the other waits on the lock and then reports no migrations to apply.

- [ ] **Step 8: Lint Dockerfile and commit**

Run: `docker run --rm -i hadolint/hadolint < docker/Dockerfile` — Expected: no errors.
`git add -A && git commit -m "feat: multi-stage docker image and compose stack"`

---

### Task 7: GitLab CI, pre-commit, dependency updates, contributor docs

**Files:**
- Create: `.gitlab-ci.yml`, `.pre-commit-config.yaml`, `.gitleaks.toml`, `renovate.json`, `CONTRIBUTING.md`

**Interfaces:**
- Produces: CI stages `lint`, `typecheck`, `test`, `security`, `build`, `deploy`. Images pushed to `$CI_REGISTRY_IMAGE:$CI_COMMIT_SHA` and `:$CI_COMMIT_REF_SLUG`; `:latest` on default branch. `deploy` is a `when: manual` placeholder job on the default branch that echoes the image tag (real target decided later, per spec §20).

- [ ] **Step 1: Write `.pre-commit-config.yaml`** with hooks: ruff (format + check), djlint (lint templates), gitleaks, hadolint (docker), check-yaml, end-of-file-fixer, trailing-whitespace, a local hook running `uv run python manage.py makemigrations --check --dry-run`.
- [ ] **Step 2: Run it**

Run: `uv run pre-commit install && uv run pre-commit run --all-files`
Expected: all hooks pass (fix and re-run if formatting hooks change files).

- [ ] **Step 3: Write `.gitlab-ci.yml`**:
  - Shared: `image: python:3.15-slim-trixie`, uv installed via its image, uv cache keyed on `uv.lock`.
  - `lint`: `ruff format --check .`, `ruff check .`, `djlint src --lint`, hadolint job (`hadolint/hadolint` image), yamllint.
  - `typecheck`: `mypy src`.
  - `test`: service `postgres:19-alpine` (alias `postgres`) and `valkey/valkey:9.1-alpine` (alias `valkey`); `DATABASE_URL=postgres://thelist:thelist@postgres:5432/thelist`, `CACHE_URL=redis://valkey:6379/0`; runs `makemigrations --check --dry-run` then `pytest --junitxml=report.xml --cov=thelist --cov-report=xml`; publishes JUnit and Cobertura reports (add `pytest-cov`).
  - `security`: `gitleaks` job (`zricethezav/gitleaks` image; `gitleaks git --log-opts="$CI_MERGE_REQUEST_DIFF_BASE_SHA..$CI_COMMIT_SHA"` on MRs, full history on default branch); `pip-audit` against `uv export --no-dev --format requirements-txt`; `include:` GitLab templates `Jobs/SAST.gitlab-ci.yml`, `Jobs/Dependency-Scanning.gitlab-ci.yml`, `Jobs/Secret-Detection.gitlab-ci.yml`.
  - `build`: `docker:29` + `docker:29-dind` service, `docker buildx build --cache-from/--cache-to type=registry,ref=$CI_REGISTRY_IMAGE:buildcache`, push tags; then `trivy image --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed $CI_REGISTRY_IMAGE:$CI_COMMIT_SHA`; then the 150 MB size check from Task 6 Step 4 as a failing gate.
  - `deploy`: manual placeholder as in Interfaces.
- [ ] **Step 4: Validate CI config**

Run: `docker run --rm -v "$PWD":/w -w /w registry.gitlab.com/gitlab-org/cli:latest ci lint` if a GitLab token is available; otherwise push to a branch on GitLab and check the pipeline.
Expected: config valid; on push, all stages green.

- [ ] **Step 5: Write `renovate.json`** (extends `config:recommended`, groups Python deps weekly, pins Docker digests) and `CONTRIBUTING.md` covering: local setup (`uv sync`, `docker compose -f compose.yaml -f compose.dev.yaml up`), pre-commit, the expand/contract migration rule (§17), adding a dependency means adding a `THIRD_PARTY` entry, the env-var/`*_FILE` secret convention.
- [ ] **Step 6: Commit** — `git add -A && git commit -m "ci: gitlab pipeline, pre-commit hooks, renovate"`

---

## Done when

- `uv run pytest` green locally; `pre-commit run --all-files` green.
- `docker compose up -d --wait` serves `/about/` and `/readyz` through Caddy.
- Image < 150 MB; GitLab pipeline green on the default branch.
