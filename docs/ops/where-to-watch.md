# Where to watch

Movie pages show where to stream, rent or buy a movie in the visitor's country:
**Stream** (subscription), **Free**, **With ads**, **Rent** and **Buy**, with provider logos.

## Data

- **Source:** TMDB's `watch/providers` (data from JustWatch). It comes with the normal
  movie fetch (`append_to_response`), so it costs no extra requests and needs no key.
- **Storage:** `Movie.watch_providers` holds provider ids per country and offer type.
  Names and logos live in `catalog.WatchProvider`.
- **Freshness:** as fresh as the movie's last TMDB refresh (`catalog.refresh_interval_days`,
  default 7). The block shows that date. TMDB's changes feed may not report availability
  changes.
- **Backfill:** movies fetched before this feature have `watch_providers = NULL`.
  `catalog.refresh_stale` treats them as overdue and works through them within about a
  day, using the TMDB budget.
- **Credit:** TMDB's terms require crediting JustWatch wherever this data is shown. The
  block carries "Streaming data from JustWatch".

## Logos

- **Download:** the worker downloads each provider's logo once (`catalog.download_provider_logo`,
  TMDB `w92`, through `TmdbClient`). It re-encodes the logo as PNG and stores it as
  `media/providers/{provider_id}-{hash}.png`.
- **Changes:** when TMDB changes a logo, the new file replaces the old one.
- **Backups:** logos live in `media/`, so backups include them.
- **Before a logo is ready:** pages show the provider's name as text.
- **Failures:** failed logos can be queued again from the admin (*Watch providers →
  Retry logo download*).

A page view never downloads anything.

## Countries

- **Who sees what:** signed-in users choose their streaming country in account settings.
  Everyone else sees `streaming.default_region` (default `NO`, editable in the admin's
  site settings).
- **Country list:** the list of countries is `src/thelist/catalog/data/watch_regions.json`.
  To regenerate it from TMDB:

  ```bash
  docker compose exec -T app python - < bin/update_watch_regions.py > /tmp/watch_regions.json \
    && mv /tmp/watch_regions.json src/thelist/catalog/data/watch_regions.json
  ```

  Write to a temporary file first: the app reads this file at start-up, and a failed run
  redirected straight into it would leave it empty.

- **Privacy:** the streaming country is personal data. It is named in the privacy policy
  (introduced in `2026-12-08.1`; current version `2026-12-08.2`) and included in the GDPR export.
