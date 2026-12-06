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
