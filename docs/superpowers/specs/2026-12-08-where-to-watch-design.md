# Where to watch — design

**Status:** approved 2026-12-08. **Size:** project.

## Intent

When someone opens a movie, the next question is "can I watch it tonight, and where?"
The movie page answers that for the visitor's own country, with recognisable provider
logos. Signed-in users choose their country, and everyone else sees the site default.

## Goals

- A "Where to watch in {country}" block on the movie page, grouped as **Stream**
  (subscription), **Free**, **With ads**, **Rent** and **Buy**. Each group shows provider
  logos with their names.
- A per-user country in account settings, with an admin-editable site default.
- Provider logos are self-hosted: downloaded once by the worker, served from `media/`.
- The JustWatch credit TMDB requires, plus a link to TMDB's watch page for that country.
- An "as of" date (the movie's last TMDB sync), because availability changes.

## Non-goals

- Filtering or sorting lists by "on my services", or a "my services" preference.
- Deep links into provider apps. TMDB only offers its own watch page.
- Prices, and availability for TV shows.
- MDBList's `streams`: one region per request, and no split between subscription and
  rent/buy.

## Anti-goals

- No remote images (CSP `img-src 'self' data:`). An anonymous request must never cause a
  download or a write to `media/`.
- No extra TMDB calls per page view. All data arrives with the existing import and refresh.
- No country guessed from IP or language. The visitor's country is a choice, never inferred.
- No cookie for anonymous visitors: they always see the site default.

## Constraints

- TMDB `GET /3/movie/{id}` accepts `append_to_response=watch/providers`. The response
  gains `"watch/providers": {"results": {"NO": {"link", "flatrate", "free", "ads",
  "rent", "buy"}, …}}`. Each entry is `{provider_id, provider_name, logo_path,
  display_priority}`.
- `logo_path` matches `tmdb.IMAGE_PATH_RE`, and logos are fetched at `w92` through
  `TmdbClient.image` (byte cap, budget, circuit breaker).
- Freshness follows `catalog.refresh_interval_days` (7). TMDB's changes feed may not
  report availability changes.
- TMDB's terms require attributing JustWatch wherever this data is shown.
- Country codes are ISO 3166-1 alpha-2. Names come from TMDB `GET /3/watch/providers/regions`.

## Approaches

Decided in conversation:

- **Source: TMDB, not MDBList.** One response covers every country, it is split by offer
  type, it needs no key, and it costs no extra calls.
- **Country: a per-user setting plus a site default.** The alternatives were one site-wide
  country, or detecting it from the browser language (often wrong, and a form of inference).
- **Logos: self-hosted (B), not text-only (A).** The user chose recognisability over
  fewer moving parts.

## Design

- **Data:**
  - `importer.apply_details` reads `data["watch/providers"]["results"]` into a new
    `Movie.watch_providers` JSON field, trimmed to `{region: {"link": str, "flatrate":
    [provider_id…], "free": […], "ads": […], "rent": […], "buy": […]}}`. Each list is
    ordered by `display_priority`.
  - The `"watch/providers"` key is removed from `Movie.raw`, so the data isn't stored twice.
  - Malformed entries are skipped.
- **Backfill (builder's call):** `Movie.watch_providers` is `null` until the first fetch.
  `refresh_stale` treats `null` as overdue, so existing movies get their data over the
  next runs. Batches are capped at `MAX_REFRESH_BATCH` and use the TMDB budget, with no
  one-off job.
- **Providers:**
  - New model `catalog.WatchProvider`, with fields:
    - `provider_id` (primary key, TMDB's id)
    - `name`
    - `logo_path`
    - `logo` (a media path, blank until downloaded)
    - `status` (pending/ready/failed)
    - `updated_at`
  - `apply_details` upserts the providers it sees. When the row is new or its `logo_path`
    changed, it queues `catalog.download_provider_logo(provider_id)` with queueing lock
    `provider-logo-{id}`, retried like posters.
  - The task fetches `w92`, re-encodes it with Pillow to PNG, and writes
    `providers/{provider_id}-{hash8}.png` atomically. It then deletes the provider's
    previous file, so there is one file per provider.
- **Regions:**
  - `catalog/data/watch_regions.json`, generated from TMDB's regions endpoint by a
    committed script (`bin/update_watch_regions.py`), maps code to English name.
  - The settings select and the site-setting validation both use it.
- **User setting:**
  - `User.watch_region = CharField(max_length=2, blank=True)`, a select on the account
    settings page ("Use site default" is blank).
  - It is included in the GDPR export under `profile`.
- **Site setting:** `streaming.default_region`, default `"NO"` (operator's choice), validated against
  `watch_regions.json`. It needs a `core` migration.
- **Display:**
  - The movie view resolves the region (the user's setting, else the site default) and
    builds groups from `movie.watch_providers[region]` with one `WatchProvider` query.
  - Each provider shows its logo (`<img>` from `MEDIA_URL`, `alt` = name, `width`/
    `height` 40) or, until the logo is ready, a text chip.
  - The block footer links to TMDB's watch page and reads "Streaming data from JustWatch".
  - The heading has the date: "Where to watch in Norway · as of 8 Dec 2026".
  - With no offers in the region: "No streaming options known in {country}." For signed-in
    users this adds a link to change the country.
- **Caching:** signed-in movie pages already send `Cache-Control: private`. Anonymous pages
  depend only on the site default, so nothing changes there.
- **Admin:** `WatchProvider` is read-only, with a "retry logo" action for failed ones.

## Privacy

The country is personal data the user chooses to give. It is added to the privacy
policy's "Your account" line and to the export. **`POLICY_VERSION` is bumped** (operator's
decision), so every signed-in user accepts the updated policy once. `tests/test_legal.py`
is updated with it; the version stays within `max_length=20`.

## Left to the builder

- The markup and styling of the block, within the CSP, accessibility and movie-page design.
- Logo dimensions on high-DPI screens (`w92` shown at 40px is already 2x).
- How retry and failure states are shown in the admin.

## Operator decisions

1. Site default country: `NO`.
2. Privacy policy: bump `POLICY_VERSION`.
