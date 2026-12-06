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
