# MDBList ratings and parental guides

With an [MDBList](https://mdblist.com) API key, every movie gets Rotten Tomatoes (critics
and audience), IMDb, Metacritic and Letterboxd scores, plus a parental guide (age and
violence, nudity, language and drinking levels). Lists can be sorted by those scores.
Without a key nothing is fetched and nothing is shown.

## Turning it on

1. Create a key at <https://mdblist.com/preferences/#api> (a free account works).
2. Add it to `.env` as `MDBLIST_API_KEY=...` (or mount a file and set
   `MDBLIST_API_KEY_FILE`). Both `app` and `worker` read it: the worker fetches, the app
   only decides whether to show scores and sort options.
3. Restart: `docker compose up -d --wait`.

The worker's hourly job `catalog.sync_mdblist` (minute 35) then backfills every movie.
Adding a movie also queues the job, so new movies get scores within minutes. To start
the backfill straight away:

```bash
docker compose exec -T worker python manage.py shell -c \
  "from thelist.catalog.tasks import sync_mdblist; sync_mdblist()"
```

## Budget

MDBList's free tier allows 1,000 requests a day (reset at 00:00 UTC). The sync uses:

- one request per movie for the backfill and for each parental-guide refresh
  (`mdblist.parental_refresh_days`, default 90);
- one request per 200 movies for the ratings refresh (`mdblist.refresh_interval_days`,
  default 7).

Each run refreshes stale ratings first (cheap), then fetches new movies newest first,
then stale parental guides. `mdblist.daily_budget` (default 800) caps the sync's own requests per UTC day, counted
in Valkey. The sync also stops while the key has 25 or fewer requests left in MDBList's
window, so a key shared with other tools is not drained. A large catalogue is backfilled
over several days; each run continues where the last one stopped.

Valkey is a disposable cache (`volatile-lru`, no persistence): cache evictions only drop
keys with a TTL and never evict `mdblist.daily_budget`'s counter, though a Valkey restart
can still reset the day's count. MDBList's own limit still holds: the sync pauses in Valkey
for `Retry-After` on the first `429`, or until the next UTC midnight when the key has 25 or
fewer requests left, and resumes automatically afterward. Keep the budget well below the
plan's daily limit if the key is shared with other tools.

A run that stops because MDBList failed (an outage, or a revoked key answering `401`) logs
`mdblist sync stopped early` at WARNING; rate and budget limits log at INFO. All three settings
are editable in the admin under site settings.

## Privacy and secrets

Only TMDB ids are sent to MDBList. The key travels as a query parameter, so:

- the `httpx` and `httpcore` loggers are held at WARNING (they log request URLs at INFO);
- client errors never carry the request URL;
- Sentry events have `apikey=` values replaced with `[Filtered]`;
- `backup` never receives the key (its environment is an allowlist).

To check the worker logs for a leaked key: `docker compose logs worker | grep -c apikey=`
should print `0`.
