# Contributing

## Setup

```bash
uv sync
uv run pre-commit install
cp .env.example .env    # set SECRET_KEY and POSTGRES_PASSWORD
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

Tests need Postgres 19 and Valkey; see the README for one-off containers. Run them with
`uv run pytest`.

## Rules

- **Latest stable versions.** New dependencies, images and tools go in at their newest
  stable release. Renovate keeps them current; don't add upper-bound pins without a reason
  written next to the pin.
- **Third-party list.** Adding a library, front-end asset or external service? Add it to
  `src/thelist/core/third_party.py`; it appears on the About page.
- **Configuration and secrets** come from environment variables. Any variable `X` can be
  supplied as a file path in `X_FILE` (Docker secrets). Never commit secrets; gitleaks runs
  in pre-commit and CI.
- **Front-end assets are vendored** under `src/thelist/static/vendor/` (no CDNs). Keep them
  byte-identical to upstream and record the version in `third_party.py`.
- **Content Security Policy.** Inline `<script>` tags need `nonce="{{ csp_nonce }}"`.
  Alpine.js uses its CSP build: put component logic in `Alpine.data(...)` in a static JS
  file, not in inline attribute expressions.

## Migrations

Migrations are applied automatically when the app container starts
(`manage.py migrate_locked`). Brief downtime during deploys is acceptable for now, but
write migrations **expand/contract** style so the previous app version keeps working
against the new schema:

1. *Expand*: add new columns/tables (nullable or with defaults); deploy code that writes both.
2. Backfill data in a separate migration or job.
3. *Contract*: drop old columns only in a later release, once no running code reads them.

CI fails if a model change has no migration (`makemigrations --check --dry-run`).
