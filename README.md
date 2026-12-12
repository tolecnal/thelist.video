# thelist.video

Create and share lists of movies: all-time favourites, seasonal lists, anything.
Movie data from [TMDB](https://www.themoviedb.org/).

The original v1 design is `docs/superpowers/specs/2026-12-06-thelist-movie-design.md`; it is
kept as history (for example, it predates email and password sign-up and the production
setup). The code, this README and `docs/ops/` describe the site as it is.

Operations guides:

- [docs/ops/production.md](docs/ops/production.md): production VM, deploys, rollback, monitoring
- [docs/ops/reverse-proxy.md](docs/ops/reverse-proxy.md): running behind Nginx Proxy Manager
- [docs/ops/backups.md](docs/ops/backups.md): backups, restore, self-test
- [docs/ops/database-roles.md](docs/ops/database-roles.md): the app's non-superuser database role
- [docs/ops/mail.md](docs/ops/mail.md): outbound mail (Resend) and DNS records
- [docs/ops/mdblist.md](docs/ops/mdblist.md): ratings and parental guides from MDBList
- [docs/ops/where-to-watch.md](docs/ops/where-to-watch.md): streaming availability

## Development

```bash
uv sync
docker run -d --name tl-pg -e POSTGRES_USER=thelist -e POSTGRES_PASSWORD=thelist -p 127.0.0.1:55432:5432 postgres:19-alpine
docker run -d --name tl-vk -p 127.0.0.1:6379:6379 valkey/valkey:9.2-alpine
uv run pytest
```

Configuration is by environment variables; see `.env.example`.

Models changed? Create a migration, and make sure none are missing:

```bash
uv run python manage.py makemigrations
uv run python manage.py makemigrations --check --dry-run   # must print "No changes detected"
```

Containers apply migrations at startup with `manage.py migrate_locked`, which holds a
Postgres advisory lock so parallel replicas don't race.

## Running the stack

```bash
cp .env.example .env            # set SECRET_KEY, FIELD_ENCRYPTION_KEYS, TMDB_READ_TOKEN, and DB passwords
docker compose up -d --wait     # app, worker, postgres 19, valkey, backup, caddy
curl -k https://localhost/readyz
```

Development with live code reload:

```bash
bin/tailwindcss -i assets/css/input.css -o build/static/css/app.css --watch &
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

The image runs as `app` (default), `worker`, or `manage <command>`:

```bash
docker compose run --rm app manage check --deploy
```

## Sign-in setup

Sign-in supports email and password, passkeys, Google and GitHub. Email + password and passkeys
work out of the box (requiring only outbound mail for verification codes); each OAuth provider is
optional: one without a client id is hidden from the sign-in page, and the page names only the
providers you set up.
The site needs no inbound internet access for this: the browser does the redirects, and the
server only needs outbound HTTPS to the provider. It does need a real host name (below).

**Google** ([Google Auth Platform](https://console.cloud.google.com/auth/overview)):

1. Branding / consent screen: app name, support email, and your domain under authorised domains.
2. Audience: "External". While the app is in "Testing", only the test users you list can sign
   in (up to 100). Publish the app to open sign-in to everyone. The scopes used (`openid`,
   `email`) need no Google verification.
3. Clients: create an OAuth client of type "Web application" with the authorised redirect URI
   `https://<host>/accounts/google/login/callback/`. Google only accepts HTTPS, a host with a
   public top-level domain (for example `dev.thelist.video`), and no raw IP address; only
   `localhost` is exempt. Add one URI per host you use (dev and production).
4. Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.

**GitHub** ([developer settings](https://github.com/settings/developers)):

1. New OAuth App. Homepage URL `https://<host>/`, authorisation callback URL
   `https://<host>/accounts/github/login/callback/`.
2. An OAuth App has a single callback URL, so create one app for dev and one for production.
3. Generate a client secret, and set `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`.

Either secret may come from a file instead (`GOOGLE_CLIENT_SECRET_FILE`, ...). After changing
them, run `docker compose up -d --force-recreate app` so the app reads the new values.

Secrets stored in the database (TOTP keys and recovery codes, queued emails, and data exports)
are encrypted with `FIELD_ENCRYPTION_KEYS`. Generate a key with:

```bash
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Admins: list their email addresses in `ADMIN_EMAILS` (or add them under *Admin allowlist* in the
admin). They must have verified that address and set up a passkey or authenticator app;
everyone else gets a 404 on `/admin/`.

## TMDB setup

Movie data and posters come from [TMDB](https://www.themoviedb.org/). Create a free account,
request an API key under **Settings → API**, and copy the **API Read Access Token** (the long
one, not the short "API key") into `TMDB_READ_TOKEN` in `.env`.

- The free API is for non-commercial use. Ads, subscriptions or affiliate links need a
  commercial agreement with TMDB first.
- All TMDB traffic goes through `thelist.catalog.tmdb`, limited to 20 requests/second by
  default. Admins can change that, the refresh interval (7 days) and the search rate limit
  (30/minute) under **Site settings** in the admin.
- Posters are downloaded once and served from `MEDIA_ROOT` in AVIF, WebP and JPEG; pages never
  load images from TMDB.
- The worker refreshes cached movies daily from TMDB's changes feed and re-checks every movie
  within the refresh interval. Movies TMDB has removed are flagged under **Movies** in the
  admin (filter "TMDB missing"), never deleted.

## Running on a LAN test box

To reach the Compose stack from other machines on your network, set in `.env`
(replace the host name and IP with yours):

```
SITE_ADDRESS=myhost, 192.168.1.20, localhost
CADDY_GLOBAL_OPTIONS=local_certs
CADDY_DEFAULT_SNI=192.168.1.20
ALLOWED_HOSTS=myhost,192.168.1.20,localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=https://myhost,https://192.168.1.20,https://localhost
```

Caddy then issues certificates from its own CA. Browsers only allow passkeys over HTTPS they
trust and on a host *name* (not an IP), so on the machine you browse from:

1. Make `myhost` resolve to the server (DNS, or a line in `/etc/hosts`).
2. Trust Caddy's root certificate:
   `docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt thelist-root.crt`,
   then import it into the OS or browser trust store.
3. Open `https://myhost/`.

Without `EMAIL_URL`, sign-up verification codes are printed in the worker log
(`docker compose logs worker`).

## Lists and sharing

- Each list is **public** (`/l/<slug>-<id>/`, on the home page, profiles, movie pages and
  in `sitemap.xml`), **unlisted** (`/u/<token>/`, anyone with the link, `noindex`) or
  **private** (owner only; everyone else gets a 404). "Get a new link" in the editor
  replaces an unlisted list's token, so a leaked link stops working.
- Limits are site settings in the admin: `lists.max_per_user` (200), `lists.max_items`
  (500) and the write rate `ratelimit.write` (60/m).
- Link previews: the worker renders a 1200x630 image (`media/og/`) for public and unlisted
  lists whenever the title or the first four movies or posters change, and deletes it when
  a list goes private or is deleted. To rebuild one by hand:
  `docker compose exec app python manage.py shell -c "from thelist.lists.tasks import render_og; render_og(list_id=<pk>)"`.

## Collection

Signed-in users can record which formats they own a movie in (4K UHD, Blu-ray, DVD, digital
and more, with Steelbook / Collector's Edition flags and a note) from the movie page or the
list editor, and browse them at `/collection/`. The collection is private. A user can opt in
(account settings) to show their format badges on their own public lists.

## GDPR and moderation

- **Privacy policy and terms** are at `/privacy/` and `/terms/`. Changing
  `POLICY_VERSION` in `settings.py` asks every signed-in user to accept again.
  Contact address: `LEGAL_CONTACT_EMAIL`.
- **Download my data**: account settings → "Download my data" builds a JSON file
  in the background. It is kept for 7 days and then removed.
- **Delete account**: account settings → "Delete account". It needs a recent sign-in
  and removes the user, their lists, sign-in methods and preview images at once.
- **Reports**: signed-in users can report a public list. Reports queue up in the admin
  under *Lists → Reports*; "Hide reported lists" hides a list and closes its reports.
- **Hiding and suspending**: admins can hide a list or suspend a user (admin actions).
  Hidden lists and every list of a suspended user are 404 for everyone except the owner,
  and lose their preview image. Suspended users get an email and can still download
  their data or delete their account.
- **Logs and metrics** keep no full IP addresses (IPv4 /24, IPv6 /48) and no paths:
  requests are counted per route, per minute, and kept for 90 days.
- **Admin dashboards** are at `/admin/dashboard/`: worker, jobs, reports and backup
  health, plus request and TMDB charts.

## Backups

The `backup` service takes an encrypted restic backup of the database and media
every night. Setup, restore steps and the self-test are in
[docs/ops/backups.md](docs/ops/backups.md).

Behind a front proxy such as Nginx Proxy Manager: see
[docs/ops/reverse-proxy.md](docs/ops/reverse-proxy.md).

## Error tracking (optional)

Set `SENTRY_DSN` to send errors to Sentry. It is off by default. When on, no cookies,
auth headers, request bodies or user details are sent: only the user's numeric id.
