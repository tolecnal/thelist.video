# Backups

The `backup` service (`docker/backup`) runs `backup.sh` every night at `BACKUP_CRON`
(default `30 2 * * *`, container time UTC). Each run:

1. records a `running` row in `core_backuprun` (shown on the admin dashboard);
2. creates the restic repository if it does not exist yet;
3. streams `pg_dump -Fc` into restic as `db.dump` (tag `db`);
4. backs up the media volume (`/data/media`, tag `media`);
5. keeps one snapshot per day for 30 days and removes older ones
   (`restic forget --keep-within-daily 30d --group-by tags --prune`);
6. marks the row `success` with the dump size, or `failed` with the end of the error output.

Without `RESTIC_REPOSITORY` and `RESTIC_PASSWORD` the run is recorded as `failed` with
"not configured", so the dashboard shows that nothing is being backed up.

restic encrypts everything client-side with `RESTIC_PASSWORD` before it leaves the host.

## Setup

1. Create a bucket at an S3-compatible provider in the EU, with versioning off and no
   public access. Create an access key that can only read and write that bucket.
2. In `.env` set:
   - `RESTIC_REPOSITORY=s3:https://<endpoint>/<bucket>`
   - `RESTIC_PASSWORD=` a long random value (`openssl rand -base64 32`)
   - `AWS_ACCESS_KEY_ID=` and `AWS_SECRET_ACCESS_KEY=` the bucket key (and
     `AWS_DEFAULT_REGION=` if the provider needs one)

   Backblaze B2 (`B2_ACCOUNT_ID`, `B2_ACCOUNT_KEY`) and Azure (`AZURE_ACCOUNT_NAME` with
   `AZURE_ACCOUNT_KEY` or `AZURE_ACCOUNT_SAS`) work the same way. The backup container gets
   only the variables listed in `compose.yaml`, never the whole `.env`: add any other
   backend's variables there — to the `backup` service, to `write_env` in
   `docker/backup/entrypoint.sh`, and to the blanked list of the `app` and `worker` services.
3. **Store `RESTIC_PASSWORD` and `FIELD_ENCRYPTION_KEYS` offline too** (a password manager
   and a paper copy). Without `RESTIC_PASSWORD` the backups cannot be decrypted; without
   `FIELD_ENCRYPTION_KEYS` encrypted MFA secrets (TOTP/recovery codes), queued mail and
   GDPR exports in a restored database cannot be read.
4. `docker compose up -d backup`

## Run a backup by hand

```sh
docker compose run --rm backup backup.sh
```

## List snapshots

```sh
docker compose run --rm backup restic snapshots
```

## Check the repository

restic verifies what it writes, but not what the bucket keeps afterwards. Once a month, read
back a sample of the data:

```sh
docker compose run --rm backup restic check --read-data-subset=5%
```

The bucket key can also delete snapshots (`forget --prune` needs that), so someone who takes
over the host could remove the backups too. Where the provider offers it, keep a second copy
the key can't delete (object lock, or a provider-side replicated bucket).

## Database login

Backups connect with `BACKUP_DATABASE_URL`, the postgres superuser: the self-test creates
and drops a scratch database, which the app's own role may not do
(`docs/ops/database-roles.md`). Restores use the app's role, so what they create belongs
to it.

## Check the scripts

`selftest.sh` backs up and restores a scratch database (`thelist_selftest`) into a
throwaway local repository. It never touches the real database or bucket. CI runs it
in the `backup-selftest` job.

```sh
docker compose run --rm backup selftest.sh
```

## Full restore onto a fresh host

1. Install Docker, clone the repository, and copy the old `.env` (or write a new one
   with the same `RESTIC_*`, `AWS_*`, `SECRET_KEY`, and `FIELD_ENCRYPTION_KEYS` values).
2. Start only the database: `docker compose up -d postgres`.
3. Restore the database and the media volume from the latest snapshots. To go back
   further, pass two ids from `restic snapshots`: a `db` snapshot and a `media`
   snapshot (`restore.sh <db-id> <media-id>`); both are checked before anything changes:

   ```sh
   set -a; . ./.env; set +a
   export RESTORE_DATABASE_URL="$DATABASE_URL"
   docker compose run --rm \
     -e RESTORE_CONFIRM=yes \
     -e RESTORE_DATABASE_URL \
     -e RESTORE_TARGET=/restore \
     -v thelist_media:/restore/data/media \
     backup restore.sh
   ```

   `restore.sh` refuses to run without `RESTORE_CONFIRM=yes`: it replaces what is in
   the database. Media files land in `/restore/data/media`, which is the media volume.
4. Start everything: `docker compose up -d`. The app runs any newer migrations on start.
5. Sign in as an admin and check the dashboard: list counts, and a recent backup run.

Restoring a single list or a single user's data is out of scope: restore the whole
database into a scratch database instead and copy what you need by hand.
