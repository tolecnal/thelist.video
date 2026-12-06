# thelist.movie

Create and share lists of movies: all-time favourites, seasonal lists, anything.
Movie data from [TMDB](https://www.themoviedb.org/).

Design: `docs/superpowers/specs/2026-12-06-thelist-movie-design.md`.

## Development

```bash
uv sync
docker run -d --name tl-pg -e POSTGRES_USER=thelist -e POSTGRES_PASSWORD=thelist -p 55432:5432 postgres:19-alpine
docker run -d --name tl-vk -p 6379:6379 valkey/valkey:9.1-alpine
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
cp .env.example .env            # then set SECRET_KEY and POSTGRES_PASSWORD
docker compose up -d --wait     # app, worker, postgres 19, valkey, caddy
curl -k https://localhost/readyz
```

Development with live code reload:

```bash
bin/tailwindcss -i assets/css/input.css -o build/static/css/app.css --watch &
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

The image runs as `app` (default), `worker`, or `manage <command>`:

```bash
docker compose run --rm app manage createsuperuser
```

## Sign-in setup

Sign-in uses Google, GitHub and passkeys (no passwords). Create one OAuth app per provider and
put its credentials in `.env`:

- **Google** ([console](https://console.cloud.google.com/apis/credentials)): OAuth client of type
  "Web application", authorised redirect URI `https://<host>/accounts/google/login/callback/`.
  Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
- **GitHub** ([settings](https://github.com/settings/developers)): OAuth App with callback URL
  `https://<host>/accounts/github/login/callback/`. Set `GITHUB_CLIENT_ID` and
  `GITHUB_CLIENT_SECRET`.

A provider without a client id is hidden from the sign-in page.

Secrets stored in the database (TOTP keys) are encrypted with `FIELD_ENCRYPTION_KEYS`. Generate
a key with:

```bash
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Admins: list their email addresses in `ADMIN_EMAILS` (or add them under *Admin allowlist* in the
admin). They must have verified that address and set up a passkey or authenticator app;
everyone else gets a 404 on `/admin/`.
