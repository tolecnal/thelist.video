# thelist.movie — Design

> Renamed 2026-12-07: the site is thelist.video. Read thelist.movie below as thelist.video.

Date: 2026-12-06
Status: approved 2026-12-06

## 1. Intent

thelist.movie is a public website where people create and share lists of movies:
all-time favourites, themed or seasonal lists ("Christmas Favourites"), anything.
Movie data comes from The Movie Database (TMDB), is cached locally, and is kept
fresh on a schedule. Lists are meant to be shared, so shared links must look good
in chat apps and social media (rich link previews).

## 2. Goals

- Users sign in with Google or GitHub (plus passkeys), and can link several
  providers to one account.
- Users create lists, add movies by searching TMDB, order them, and pick a poster
  per movie (default poster unless they choose another).
- Each list is **public**, **unlisted** (reachable only by its link), or **private**
  (owner only).
- Shared list links render rich previews (Open Graph / Twitter card with a
  generated preview image).
- Movie data and posters are cached locally; TMDB is never hit on a normal page view.
- Cached movies are re-checked against TMDB on a schedule (default weekly,
  admin-configurable).
- Admin interface, restricted to listed admins, showing performance of our own
  endpoints and of TMDB calls.
- GDPR compliance built into the app.
- Small, fast containers; GitLab CI enforcing formatting, linting, tests, secret
  scanning and dependency/image scanning.

## 3. Non-goals (v1)

- Facebook login (dropped for now; allauth makes adding it later a config change).
- Monetisation of any kind. **Note:** TMDB's free API terms are non-commercial.
  Ads, subscriptions or affiliate links require a TMDB commercial agreement first.
- Social features beyond sharing: follows, likes, comments, notifications.
- Native mobile apps or a public third-party API.
- GitHub Actions pipelines (GitLab first; GitHub mirror comes in a later round).
- Translations (UI is English; code is i18n-ready with `gettext` from the start).

## 4. Anti-goals (failure even if it "works")

- Exceeding or abusing TMDB rate limits, or hot-linking TMDB on page views.
- A private list ever visible to anyone but its owner (including via previews,
  sitemaps, search engines, caches, or the admin UI listing its contents casually).
- Tracking cookies or third-party analytics that would need a consent banner.
- Secrets stored in plaintext in the database.
- Bloated images: the app image is optimised to contain only what it needs at runtime
  (multi-stage build, no build tools, no dev dependencies). There is no fixed size cap.

## 5. Constraints

- Language: Python. Framework: Django + HTMX (chosen, see §6).
- Database: PostgreSQL 19 in Docker (`postgres:19-alpine`; tag verified to exist).
- Schema changes via migrations that are applied automatically on deploy.
- Movie data source: TMDB API v3, using a read access token.
- Repo hosted on GitLab (primary) and GitHub (later).
- About page must state "This product uses the TMDB API but is not endorsed or
  certified by TMDB", show the TMDB logo per TMDB's attribution rules, and list
  all third-party tools/libraries used (with licences).

## 6. Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| **A. Django + HTMX** (server-rendered, Alpine.js for small client bits, Tailwind) | One language, one app image. django-allauth gives OAuth, account linking, passkeys. Built-in migrations and admin. OG tags trivial. Feels like a fast site rather than an SPA. | **Chosen** by the user. |
| B. FastAPI + SvelteKit | Most app-like UI, reusable JSON API. Two languages and containers; auth, linking, GDPR flows and admin built by hand; Alembic migrations need more care. | Rejected: more plumbing for the same must-haves. |
| C. TypeScript full stack (SvelteKit + Drizzle) | One language end to end, but drops the Python preference and gains nothing A lacks. | Rejected. |

## 7. Architecture

```
            ┌──────────────┐
 browser ──▶│ Caddy (TLS,  │──▶ /media/posters, /media/og  (served directly)
            │ reverse proxy│──▶ app (Django, ASGI/WSGI server)
            └──────────────┘
                              app ──▶ Postgres 19
                              app ──▶ Valkey (cache, rate-limit counters)
                              worker (same image, different command)
                                   ──▶ TMDB API, image.tmdb.org
                                   ──▶ Postgres, Valkey, media volume
                              backup job ──▶ off-site storage
```

Containers:

- **app**: Django. Python slim base, built with `uv` in a multi-stage Dockerfile;
  Tailwind compiled in a build stage with the standalone Tailwind CLI (no Node in
  the final image). Static files served via WhiteNoise. Runs `migrate` at start
  (guarded by a Postgres advisory lock so parallel replicas don't race).
- **worker**: same image; runs background jobs and the scheduler.
- **postgres**: `postgres:19-alpine`.
- **valkey**: cache and rate-limit counters.
- **caddy**: TLS, compression, serves media files, sets cache headers.
- **backup**: scheduled `pg_dump` + media sync to S3-compatible storage.

Job queue: builder's choice, with a preference for a Postgres-backed queue
(e.g. Procrastinate, or Django's tasks framework with a DB backend) to avoid more
infrastructure. Needs periodic scheduling.

## 8. Authentication and accounts

- django-allauth with `socialaccount` (Google, GitHub) and `mfa` (WebAuthn passkeys,
  `MFA_PASSKEY_LOGIN_ENABLED = True`; TOTP + recovery codes available).
- No username/password signup in v1. A user's account is created on first social
  or passkey sign-up. Passkey-only sign-up requires an email address, verified by
  an emailed code (allauth's login-by-code / email verification).
- Sign-up requires confirming the user is 13 or older (Norwegian digital consent
  age) and accepting the current privacy policy and terms.
- **Account linking**: from account settings, "Connect GitHub/Google" uses
  allauth's `process="connect"`. Automatic linking by matching email is allowed
  only when the provider reports the email as verified (Google, GitHub both do).
  A user cannot remove their last sign-in method.
- Do not store provider OAuth tokens (`SOCIALACCOUNT_STORE_TOKENS = False`). We
  only need identity.
- Admins must have a passkey or TOTP enabled to reach the admin area.

## 8a. Email

- Outbound transactional email is in scope: email verification codes, data
  export ready, account deletion confirmation, policy change notices.
- Delivery is configurable by env: plain **SMTP** (any provider or own server) or
  a transactional provider API (Postmark, Mailgun, SES, …) via django-anymail.
- Sent from the worker (never blocking a request). Plain-text + HTML templates.
- The chosen mail provider is listed as a data processor in the privacy policy.
- No marketing email in v1.

## 9. Domain model (core)

- **Movie**: `tmdb_id` (unique), title, original title, release date, overview,
  runtime, genres, tagline, IMDb id, a `raw` JSONB copy of the TMDB payload,
  `last_synced_at`, `tmdb_changed_at`, `default_poster` (FK to Poster).
- **Poster**: movie FK, TMDB `file_path`, language, width/height, vote average,
  is_default, local file paths per generated size, download status.
- **MovieList**: owner, title, slug, description, visibility
  (`public | unlisted | private`), `share_token` (random, for unlisted URLs;
  regenerable to revoke a leaked link), created/updated, `og_image` path +
  hash of contents used to generate it.
- **ListItem**: list FK, movie FK, position (ordering), optional note,
  `poster` FK nullable (null = use movie's default poster).
- **SiteSetting**: key/value for admin-tunable values (refresh interval, TMDB
  request budget, rate-limit thresholds).
- **Admin allowlist**: see §13.
- **Metrics tables**: see §13.
- **PolicyAcceptance**: user, policy version, accepted_at (GDPR, §12).

Poster choice is **per list item** (the same movie can show a different poster in
a different list). Marked as builder's call; revisit if the user wants per-user.

URLs:

- Public: `/l/<slug>-<short-id>/`
- Unlisted: `/u/<share_token>/` (noindex, excluded from sitemap)
- Private: owner-only, 404 for everyone else (not 403, to avoid confirming existence).

## 10. TMDB integration ("respect the API at all times")

- One central TMDB client. Every call goes through it. No other code talks to TMDB.
- **Global request budget** enforced with a token bucket in Valkey, set well below
  TMDB's documented limit (default 20 req/s, admin-tunable). Honour `429` with
  `Retry-After` and exponential backoff with jitter. Circuit breaker on repeated
  5xx.
- Use `append_to_response=images,release_dates,external_ids` so one movie fetch
  is one request.
- Adult titles are excluded everywhere: `include_adult=false` on all searches,
  and movies flagged `adult` by TMDB are rejected on add and hidden if a refresh
  flips the flag.
- Search results from TMDB are cached in Valkey (e.g. 24 h, keyed by normalised
  query + page). The search endpoint is also user-rate-limited (§11).
- Every call records endpoint, status, latency, bytes and retry count (§13).
- Proper `User-Agent` identifying thelist.movie.

### Adding a movie

1. User searches; results come from cached TMDB search.
2. On add, if the movie isn't cached: fetch details + images, store Movie and
   Poster rows, enqueue download of the default poster. The UI shows a placeholder
   until it's ready.
3. Other posters are downloaded lazily, when a user opens the poster picker.

### Refresh schedule

- A periodic job uses TMDB's `/movie/changes` endpoint (covers changed IDs since a
  date, max 14-day window) to find which of *our* cached movies changed, and
  refetches only those.
- In addition, any movie whose `last_synced_at` is older than the configured
  interval (default 7 days) is refetched, spread out over time so it doesn't spike.
- If the default poster changes, the new one is downloaded. Posters that users
  picked are kept even if TMDB removes them.
- If TMDB returns 404 for a movie, it is flagged (not deleted) and shown in admin.

### Image pipeline

1. Download original-quality poster once from `image.tmdb.org`.
2. Generate local sizes (e.g. 185 / 342 / 500 / 780 px wide) in AVIF and WebP,
   plus a JPEG fallback (Pillow, with AVIF support).
3. Serve from local storage via Caddy with long cache headers and
   content-hashed filenames. `<picture>` + `srcset` in templates.
4. Storage path abstracted (Django storages), so moving to S3-compatible storage
   later is a config change.

## 11. Our own API: rate limiting and abuse

- Valkey-backed rate limiting middleware/decorators, per authenticated user and
  per IP (IP taken from Caddy's `X-Forwarded-For`, trusted only from Caddy).
- Different budgets per endpoint class: TMDB search (strictest), writes
  (list/item create/edit), auth endpoints, general page views.
- Over budget returns `429` with `Retry-After`; HTMX shows a friendly message.
- Thresholds are admin-tunable (`SiteSetting`).
- Additional limits: max lists per user and max items per list (defaults e.g.
  200 / 500, tunable) to stop abuse.
- Report-a-list button on public lists, signed-in users only, rate-limited.
  Moderation queue in admin: hide/unhide a list; suspend/unsuspend a user.
- **Hidden list**: returns 404 to everyone except its owner (who sees a "hidden by
  moderation" notice); OG image deleted; removed from sitemap.
- **Suspended user**: can sign in, but only to reach account settings to export
  or delete their data. All their lists return 404 publicly, OG images deleted,
  removed from sitemap. They are notified by email.

## 12. GDPR

- **Data controller**: the site owner, an individual based in Norway. Legal
  texts are drafted in-repo as a generic, EU/EEA-friendly starting point (GDPR,
  Norwegian Datatilsynet as supervisory authority) for the owner to review; they
  are not legal advice.
- **Minimum age**: 13 (Norway), confirmed at sign-up.
- **Privacy policy** and **terms** pages, versioned. Users accept on sign-up;
  acceptance recorded in `PolicyAcceptance`. A new version prompts re-acceptance.
- **Data export**: account settings → "Download my data" produces a JSON file
  (profile, linked providers, lists, items, notes) via a background job.
- **Account deletion**: self-service. Hard-deletes the user, their lists, items,
  social accounts, MFA devices and OG images. Confirmation required. Done within
  the request or as a job; no soft-delete retention of personal data.
- **Cookies**: only strictly necessary cookies (session, CSRF). No analytics or
  tracking cookies, so no consent banner is needed. If analytics are added later,
  they must be cookieless and self-hosted, or a banner must be added.
- **Logs and metrics**: client IPs truncated (/24 for IPv4, /48 for IPv6) before
  storage; request metrics keep no user identifiers; retention 90 days.
- **Data processors** listed in the privacy policy (hosting, backup storage,
  Google/GitHub as identity providers, TMDB).
- Email addresses are personal data: never shown publicly. Public profile shows
  a display name only.

## 13. Admin interface

- Access: only users on the admin allowlist. Allowlist bootstrapped from an env
  var (`ADMIN_EMAILS`) and editable in the admin by existing admins. Allowlisted
  users must have MFA/passkey. Everyone else gets 404 on `/admin/`.
- Base: Django admin (customised theme), plus custom dashboard pages.
- **Our API performance**: middleware records per-request route name, method,
  status, latency. Aggregated into per-minute rollups (count, error count,
  p50/p95/p99 latency) in Postgres. Raw samples are not kept long term.
- **TMDB performance**: per-call records from the TMDB client, rolled up the same
  way: request count, latency percentiles, 4xx/5xx/429 counts, retries, current
  token-bucket headroom, refresh-job backlog.
- Dashboards show 24 h / 7 d / 30 d charts (server-rendered, a small chart lib).
- Settings page for `SiteSetting` (refresh interval, TMDB budget, rate limits).
- Moderation queue (§11), flagged movies (TMDB 404s), job status and failures.
- Optional: a `/metrics` Prometheus endpoint (internal-only) exposing the same
  numbers. Builder's call.

## 14. Secrets and encryption at rest

- Secrets that live in the database (e.g. MFA TOTP secrets, any admin-entered
  API credentials) are encrypted at field level.
  Use `cryptography` Fernet/MultiFernet with keys from the environment,
  supporting key rotation (new key first, old keys still decrypt). allauth MFA's
  adapter `encrypt`/`decrypt` hooks are used for its secrets.
- The TMDB token, Django `SECRET_KEY`, OAuth client secrets and encryption keys
  come from environment/secret files, never from the DB or the repo.
- Postgres volume and backups: backups encrypted before upload (e.g. `age` or
  restic). Disk-level encryption is the host's responsibility.

## 15. Link previews

- Every public and unlisted list page has `og:title`, `og:description`,
  `og:image`, `og:url`, `twitter:card=summary_large_image`.
- `og:image` is a generated 1200×630 image: list title + collage of the first
  posters + small site branding. Generated by the worker with Pillow, cached on
  disk, regenerated when the list's title or first N items change (content hash).
- Private lists: no OG data. Bots get the same 404 as everyone else.
- Unlisted lists: OG preview works (that's the point of sharing), but
  `noindex, nofollow` and not in the sitemap.
- Public lists in `sitemap.xml`. Movie pages get OG tags too (poster image).

## 16. UI

- Tailwind CSS, HTMX for partial updates, Alpine.js for small widgets.
- Key interactions: live search-as-you-type (debounced, rate-limited), add to list,
  drag-to-reorder (SortableJS + HTMX post), poster picker modal, visibility
  toggle with copy-link button.
- Dark/light theme following the OS, with a toggle.
- Responsive, mobile-first; accessible (keyboard reorder alternative, labels,
  contrast).
- Pages: home (featured/recent public lists), list view, list editor, movie page
  (which public lists include it), user profile (their public lists), account
  settings (providers, passkeys, export, delete), about, privacy, terms.

## 17. Migrations

- Django migrations, generated by developers and committed.
- CI fails if models change without a migration (`makemigrations --check --dry-run`).
- App container runs `migrate` on start, under a Postgres advisory lock.
- Brief downtime during deploys is acceptable in v1 (`docker compose up -d`
  restart). Migrations are still written expand/contract-style (compatible with
  the previous app version) so zero-downtime deploys can be added later.
  Documented in CONTRIBUTING.

## 18. CI/CD (GitLab)

Stages:

1. **lint**: `ruff format --check`, `ruff check` (incl. bandit-style `S` rules),
   `djlint` for templates, `hadolint` for Dockerfiles, YAML lint.
2. **typecheck**: mypy with django-stubs (or pyright; builder's call).
3. **test**: pytest + pytest-django against a `postgres:19-alpine` service;
   migration check; coverage report.
4. **security**: gitleaks (secret leaks, full history on MR), `pip-audit`
   (dependencies), GitLab SAST/Dependency Scanning templates, Trivy scan of the
   built image (fail on high/critical with a fix available).
5. **build**: Docker Buildx with layer caching, push to the GitLab registry,
   tagged by commit SHA and branch/tag.
6. **deploy**: manual job for production (target TBD, see §20).

Also: `pre-commit` config mirroring lint and secret checks locally; Renovate (or
Dependabot later on GitHub) for dependency updates; `uv.lock` committed.

## 19. Ops

- `docker-compose.yml` for local dev and a production compose (or equivalent)
  file.
- Health endpoints: `/healthz` (liveness), `/readyz` (DB + Valkey).
- Structured JSON logs to stdout.
- Error tracking: Sentry-compatible SDK (self-hosted GlitchTip or Sentry);
  optional, configured by env var.
- Backups: nightly `pg_dump` and media sync, encrypted, to S3-compatible storage;
  30-day retention; documented restore procedure, tested.

## 20. Left to the builder

- Slug behaviour on rename (old slugs redirect), profile URL scheme, backup
  storage provider.
- Choice of job queue (Postgres-backed preferred), ASGI/WSGI server, chart
  library, mypy vs pyright.
- Exact rate-limit numbers and image sizes (defaults above are starting points).
- Visual design details within §16.
- Deployment target is not decided. Build for Docker Compose on a single host
  first; keep everything config-by-env so it can move to another platform later.
