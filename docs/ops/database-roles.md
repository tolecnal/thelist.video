# Database roles

The app has two database roles:

| Role | Kind | Used by |
|---|---|---|
| `POSTGRES_USER` (`thelist`) | superuser, created by the postgres image | the postgres container itself; backups (`BACKUP_DATABASE_URL`) |
| `APP_DB_USER` (`thelist_app`) | `NOSUPERUSER NOCREATEDB NOCREATEROLE` | `app` and `worker` (`DATABASE_URL`) |

The app's role owns the app's database, its `public` schema and every table, sequence,
function and type in it. Migrations (Django's and procrastinate's) can therefore alter
anything they created. What it can't do is what only a superuser can: run programs on the
database server (`COPY ... TO PROGRAM`), read or write server files, create roles, change
server settings, or reach other databases. A bug in the internet-facing app gets no more
than the app's own data.

The app and worker never receive the superuser's password: `compose.yaml` blanks
`POSTGRES_PASSWORD` and `BACKUP_DATABASE_URL` for them.

`docker/postgres/app-role.sql` creates the role and hands everything over. It is safe to
run again: it creates only what is missing, changes only what the role doesn't own yet,
and fails if anything in `public` is still owned by someone else.

## New installs

Set `APP_DB_USER`, `APP_DB_PASSWORD`, `DATABASE_URL` (with the app's role) and
`BACKUP_DATABASE_URL` (with the superuser) in `.env`, as in `.env.example`. The postgres
container creates the role on the first start of a new volume
(`docker/postgres/initdb/10-app-role.sh`).

## Existing installs (once)

1. Take a backup: `docker compose run --rm backup backup.sh`.
2. In `.env`:
   - add `APP_DB_USER=thelist_app` and `APP_DB_PASSWORD=` with a new password
     (`openssl rand -hex 24`; hex needs no escaping in a URL);
   - set `BACKUP_DATABASE_URL` to the current `DATABASE_URL` (the superuser);
   - change `DATABASE_URL` to use `thelist_app` and the new password.
3. Recreate the database container with the new settings, and hand the database over:

   ```sh
   docker compose up -d --no-deps --wait postgres
   docker compose exec postgres sh /opt/thelist/postgres/app-role.sh
   ```

   It prints `app-role: thelist_app owns database thelist`.
4. Restart the app and worker on the new role: `docker compose up -d --wait`.
5. Check: `/readyz` answers 200, and the worker log shows jobs running.

To change the app's password later, set the new `APP_DB_PASSWORD` and `DATABASE_URL`,
run steps 3 and 4 again.

## Restores

`restore.sh` restores with `--no-owner`, so whatever it creates belongs to the role it
connects as. Restore as the app's role (`RESTORE_DATABASE_URL` = `DATABASE_URL`, as in
`docs/ops/backups.md`). If a restore ever ran as the superuser, run
`app-role.sh` (step 3) afterwards.
