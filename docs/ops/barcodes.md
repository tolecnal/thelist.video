# Physical Media Barcode Lookup (Disq APIs & UPCitemdb)

`/collection/` lets signed-in users add movies directly to their collection by typing a retail
UPC/EAN/GTIN barcode or scanning it with their phone camera (Android Chrome and iOS Safari).

## Lookup order

1. **Local database cache (`catalog.BarcodeMapping`)**: any barcode previously confirmed by a user
   resolves instantly with zero external API calls.
2. **Valkey 24-hour cache (`barcode:v1:<digits>`)**: avoids repeating upstream lookups for the same
   barcode.
3. **Disq Product API (`https://docs.disqapis.com/`, GraphQL via RapidAPI)**: queried first when
   `DISQ_API_KEY` is set. Returns product name, release date, video resolution (for 4K UHD /
   Blu-ray / DVD detection), and TMDB / IMDb IDs where available.
4. **UPCitemdb keyless fallback (`https://api.upcitemdb.com/prod/trial/lookup`)**: queried when
   `DISQ_API_KEY` is blank or Disq has no match (unless `UPCITEMDB_ENABLED=0`). Extracts movie
   title, release year, format, Steelbook, and Collector's Edition hints and searches TMDB.

## Configuration (`.env`)

```dotenv
# Optional Disq Product API (RapidAPI subscription key). Leave empty to use keyless UPCitemdb + DB cache.
DISQ_API_KEY=
DISQ_API_URL=https://disq-product-api.p.rapidapi.com/graphql
DISQ_API_HOST=disq-product-api.p.rapidapi.com
UPCITEMDB_ENABLED=1
```

## Camera scanning (Android & iOS)

- `docker/Caddyfile` sets `Permissions-Policy "camera=(self), ..."` so only our own origin may
  access the camera (never third-party embeds; microphone and geolocation stay disabled).
- On **Android Chrome** (and other browsers supporting `BarcodeDetector`), scanning uses the
  native hardware-accelerated detector.
- On **iOS Safari** (and Firefox / desktop browsers without `BarcodeDetector`), scanning falls
  back automatically to the self-hosted pure-JS `@zxing/library` UMD bundle
  (`src/thelist/static/vendor/zxing.min.js`) with zero `eval`, zero `wasm-unsafe-eval`, and zero
  external CDN requests.
