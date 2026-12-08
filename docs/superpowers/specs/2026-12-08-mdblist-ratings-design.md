# MDBList ratings and parental guide — design

**Status:** approved 2026-12-08. **Size:** small project (one feature, one new model).

## Intent

Movie pages show only TMDB's own rating today. Visitors choosing what to watch want the
scores they know: Rotten Tomatoes (critics and audience), IMDb, Metacritic and Letterboxd.
Parents also want to know why a film is rated the way it is. MDBList aggregates both behind
one API key. When the operator configures a key, the data appears for every movie, new
and old, with no further action.

## Goals

- Show Rotten Tomatoes critics and audience, IMDb, Metacritic and Letterboxd scores on
  the movie page, each linking to its source.
- Show a parental guide: recommended age plus violence, nudity, language and drinking
  levels with their written summaries.
- Sort lists by RT critics, RT audience, IMDb and Metacritic. Table and Expanded views show
  RT critics and IMDb columns.
- Fetch automatically for new imports. Backfill every existing movie. Refresh periodically.
- Credit MDBList on the movie page and the About page.

## Non-goals

- Streaming availability (JustWatch data, its own attribution rules): a later step.
- Trakt, TMDB-via-MDBList, RogerEbert and MyAnimeList scores, critic reviews, keywords.
- TV shows.

## Anti-goals

- No third-party logos or remote images (CSP `img-src 'self' data:`).
- The key never appears in logs, errors, page output or the GDPR export.
- No MDBList calls from web requests: a slow or failing MDBList must not slow a page.
- Without a key, nothing is fetched, nothing is shown, and the sort options are hidden.

## Constraints (from the live API, 2026-12-08)

- Base `https://api.mdblist.com`, key as query parameter `apikey`.
- `GET /tmdb/movie/{tmdb_id}?append_to_response=parental` returns one movie with
  `ratings` and `parental`. `POST /tmdb/movie/` with `{"ids": [...]}` (at most 200)
  returns a list of movies **without** `parental`; unknown IDs are simply absent. The
  batch counts as one read.
- `ratings` is a list of `{source, value, score, votes, url}`, where `url` is a path on the
  source's site. Sources used: `tomatoes` (RT critics, `value` 0–100, extra `fresh`),
  `popcorn` (RT audience, 0–100), `imdb` (`value` 0–10), `metacritic` (0–100),
  `letterboxd` (`value` 0–5). Missing data shows up as `null`.
- `parental`: `{age, source (csm|imdb|ai), categories: [{key, label, score 0–5, level,
  summary}]}`. Also top-level `age_rating` and `certification`.
- Limits: 1,000 requests a day on the free tier (resets 00:00 UTC), 1,000 reads per
  5 minutes. Headers `X-RateLimit-Remaining` and `X-RateLimit-Reset`. A `429` carries
  `Retry-After`.

## Approaches considered

1. **A `MovieScores` model with typed columns (chosen).** Sorting is plain SQL with
   NULLS LAST. A TMDB refresh can't clobber it, and it carries its own fetch timestamps.
2. Store the MDBList JSON in `Movie.raw`: sorting would need JSON casts, and
   `apply_details` overwrites `raw` on every TMDB refresh.
3. Fetch on page view, then cache: puts a third-party call on the request path, against the
   anti-goals.

## Design

- **Config:** `MDBLIST_API_KEY` (read with `env_secret`, may be empty). Site settings:
  `mdblist.refresh_interval_days` (7), `mdblist.parental_refresh_days` (90),
  `mdblist.daily_budget` (800, keeping headroom on the 1,000 free tier).
- **Model `catalog.MovieScores`** (one to one with `Movie`, `related_name="scores"`):
  - `rt_critic`, `rt_critic_votes`, `rt_audience`, `rt_audience_votes`,
    `metacritic`, `metacritic_votes`: small ints, nullable.
  - `imdb_rating` (decimal 0.0–10.0), `imdb_votes`, `letterboxd_rating` (decimal
    0.00–5.00), `letterboxd_votes`: nullable.
  - `rt_certified_fresh` (bool), `links` (JSON: source to path).
  - `parental_age`, `certification`, `parental` (JSON categories).
  - `fetched_at`, `parental_fetched_at`.
- **Client `catalog.mdblist`:** httpx with timeouts. It raises a typed error on 429
  (carrying Retry-After), 5xx or a network error. It reads the rate-limit headers into a
  daily counter in Valkey, which `daily_budget` caps. Its `repr` and errors never contain
  the key.
- **Task `catalog.sync_mdblist`** (hourly via periodic, also queued after each import,
  `queueing_lock`):
  1. Movies with no `MovieScores` row (new imports and the backfill): single GET with
     `parental`, one by one, within the budget.
  2. Ratings older than `refresh_interval_days`: batch POST in chunks of 200.
  3. Parental older than `parental_refresh_days`: single GET, within the budget.
  It stops for the run on budget exhaustion or `429`. Adult and `tmdb_missing` movies are
  skipped. A movie MDBList doesn't know gets an empty row with `fetched_at` set, so it
  isn't asked for again until the next refresh.
- **Display:**
  - The movie page gets a score row: RT critics %, RT audience %, IMDb x.x/10,
    Metacritic, Letterboxd x.x/5. Each value is text linking to the source.
  - Under it, a collapsible "Parental guide": age, then per category its level and summary.
  - A credit line: "Ratings and parental guide via MDBList".
  - Lists get sort options `rt_critic_desc`, `rt_audience_desc`, `imdb_desc` and
    `metacritic_desc`, shown only when the key is set. A movie without a score sorts last.
  - Table and Expanded views show RT critics and IMDb.
  - The About page credits MDBList.
- **Privacy:** only TMDB IDs are sent, with no personal data, so the privacy policy and
  `POLICY_VERSION` don't change.

## Left to the builder

The exact markup and styling of the score row and the parental guide, which must follow
the existing movie-page design and the CSP and accessibility guardrails. Also the name of
the Valkey budget key.
