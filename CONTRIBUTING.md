# Contributing

## Setup

```bash
uv sync
uv run pre-commit install
cp .env.example .env    # set SECRET_KEY, FIELD_ENCRYPTION_KEYS, TMDB_READ_TOKEN and the DB passwords
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

Tests need Postgres 19 and Valkey; see the README for one-off containers. Run them with
`uv run pytest`.

## Rules

- **Latest stable versions.** New dependencies, images and tools go in at their newest
  stable release, and stay there: `renovate.json` describes the updates, but no Renovate bot
  runs against the GitLab project yet, so check by hand (`uv pip list --outdated`, the image
  digests in the Dockerfiles) until one does. Don't add upper-bound pins without a reason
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

## Rotating the encryption key

1. Generate a new key and put it **first** in `FIELD_ENCRYPTION_KEYS` (keep the old one after it).
2. Deploy.
3. Run `docker compose run --rm app manage rotate_encryption_keys`.
4. Remove the old key from `FIELD_ENCRYPTION_KEYS` and deploy again.

## Policy changes

Changing the privacy policy or terms? Bump `POLICY_VERSION` in `src/thelist/settings.py`.
Signed-in users are asked to accept the new version before they can continue.

## Updating the Tailwind CLI and restic

`docker/Dockerfile` pins the Tailwind CLI, and `docker/backup/Dockerfile` pins restic, each
with its release's SHA256 checksums. When Renovate bumps `TAILWIND_VERSION` or
`RESTIC_VERSION`, it runs `python3 bin/update_checksums.py tailwind` (or `restic`) to refresh
the checksums in the same merge request. If your Renovate setup doesn't allow that command,
the image build fails on the checksum check: run the script yourself and commit the result.

## Merging

Merge requests are merged **fast-forward only**, and only with a green pipeline. When `main`
has moved on since you branched, press "Rebase" in the merge request (or rebase locally and
push); the pipeline runs again on the rebased commit.

The merge request pipeline runs every check (lint, types, tests, security scans) and builds and
scans the images. Because a fast-forward merge puts exactly that commit on `main`, the `main`
pipeline skips the checks: it tags the image the merge request already built as `latest`,
re-runs the Trivy scans (to catch vulnerabilities published since), and offers the deploy job.
A direct push to `main` has no merge request image, so its pipeline builds the images itself.
