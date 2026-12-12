#!/bin/bash
# End-to-end check of backup.sh and restore.sh. It never touches the real database or
# repository: it works in a scratch database and a throwaway local restic repository.
set -euo pipefail

: "${DATABASE_URL:?}"
SCRATCH_DB=thelist_selftest
ADMIN_URL="$DATABASE_URL"
base_url="${DATABASE_URL%%\?*}"
query_url="${DATABASE_URL#"$base_url"}"
SCRATCH_URL="${base_url%/*}/${SCRATCH_DB}${query_url}"
WORK="$(mktemp -d)"
export DATABASE_URL="$SCRATCH_URL"
export RESTIC_REPOSITORY="$WORK/repo" RESTIC_PASSWORD=selftest
export MEDIA_DIR="$WORK/media"

# shellcheck source=dburl.sh
source "$(dirname "$0")/dburl.sh"

fail() { echo "SELFTEST FAILED: $*" >&2; exit 1; }
q() {
  local conn
  (
    db_conn conn "$1"
    psql "$conn" -qtAX -v ON_ERROR_STOP=1 -c "$2"
  )
}
cleanup() {
  q "$ADMIN_URL" "DROP DATABASE IF EXISTS $SCRATCH_DB WITH (FORCE)" > /dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

q "$ADMIN_URL" "DROP DATABASE IF EXISTS $SCRATCH_DB WITH (FORCE)" > /dev/null
q "$ADMIN_URL" "CREATE DATABASE $SCRATCH_DB" > /dev/null
# The columns backup.sh writes (the real table comes from the Django migration).
q "$SCRATCH_URL" "CREATE TABLE core_backuprun (id bigserial PRIMARY KEY,
  started_at timestamptz NOT NULL, finished_at timestamptz, status varchar(10) NOT NULL,
  db_bytes bigint, message text NOT NULL)"
q "$SCRATCH_URL" "CREATE TABLE selftest (v text); INSERT INTO selftest VALUES ('hello')"
mkdir -p "$MEDIA_DIR/og"
echo poster > "$MEDIA_DIR/og/sample.jpg"
# Exercise non-root media ownership restoration (app/worker run as 10001:10001).
if [ "$(id -u)" -eq 0 ]; then
  chown -R 10001:10001 "$MEDIA_DIR/og"
fi

echo "--- the cron job's shell can load the saved environment"
BACKUP_ENV_FILE="$WORK/cron.env" entrypoint.sh write-env
# busybox crond runs jobs with /bin/sh (ash), not bash.
sh -c ". '$WORK/cron.env' && [ \"\$RESTIC_REPOSITORY\" = '$RESTIC_REPOSITORY' ]" \
  || fail "cron cannot load the saved environment"

echo "--- an old snapshot from another host is pruned"
restic init > /dev/null
echo old | restic backup --stdin --stdin-filename db.dump --tag db --host stray \
  --time "$(date -u -d @$(( $(date +%s) - 40 * 86400 )) '+%Y-%m-%d %H:%M:%S')" > /dev/null

echo "--- backup"
backup.sh
[ "$(restic snapshots --host stray --json | grep -o '"short_id"' | wc -l)" -eq 0 ] \
  || fail "40-day-old snapshot from another host survived forget"
[ "$(q "$SCRATCH_URL" "SELECT status FROM core_backuprun ORDER BY id DESC LIMIT 1")" = success ] \
  || fail "backup run not recorded as success"
[ "$(q "$SCRATCH_URL" "SELECT db_bytes > 0 FROM core_backuprun ORDER BY id DESC LIMIT 1")" = t ] \
  || fail "db_bytes not recorded"

echo "--- restore refuses without RESTORE_CONFIRM"
if RESTORE_DATABASE_URL="$SCRATCH_URL" restore.sh 2> /dev/null; then fail "restore ran unconfirmed"; fi

echo "--- restoring one snapshot id alone is refused before anything changes"
db_id="$(restic snapshots --tag db --latest 1 --json | grep -o '"short_id":"[^"]*"' | head -1 | cut -d'"' -f4)"
if RESTORE_CONFIRM=yes RESTORE_DATABASE_URL="$SCRATCH_URL" restore.sh "$db_id" 2> /dev/null; then
  fail "restore.sh accepted a db snapshot id without a media snapshot id"
fi
[ "$(q "$SCRATCH_URL" "SELECT v FROM selftest")" = hello ] || fail "refused restore changed the db"

echo "--- lose data, then restore"
q "$SCRATCH_URL" "DROP TABLE selftest"
rm -rf "$MEDIA_DIR/og"
RESTORE_CONFIRM=yes RESTORE_DATABASE_URL="$SCRATCH_URL" restore.sh
[ "$(q "$SCRATCH_URL" "SELECT v FROM selftest")" = hello ] || fail "database row not restored"
[ "$(cat "$MEDIA_DIR/og/sample.jpg")" = poster ] || fail "media file not restored"

echo "--- a broken repository is recorded as failed"
if RESTIC_REPOSITORY=/proc/selftest/no-such-repo backup.sh 2> /dev/null; then
  fail "backup.sh succeeded against a broken repository"
fi
[ "$(q "$SCRATCH_URL" "SELECT status FROM core_backuprun ORDER BY id DESC LIMIT 1")" = failed ] \
  || fail "failed run not recorded"
[ -n "$(q "$SCRATCH_URL" "SELECT message FROM core_backuprun ORDER BY id DESC LIMIT 1")" ] \
  || fail "failed run has no message"

echo "--- a missing repository setting is recorded as failed, not skipped silently"
if RESTIC_REPOSITORY="" backup.sh 2> /dev/null; then
  fail "backup.sh succeeded without RESTIC_REPOSITORY"
fi
[ "$(q "$SCRATCH_URL" "SELECT status FROM core_backuprun ORDER BY id DESC LIMIT 1")" = failed ] \
  || fail "unconfigured run not recorded"
q "$SCRATCH_URL" "SELECT message FROM core_backuprun ORDER BY id DESC LIMIT 1" \
  | grep -q "not configured" || fail "the run's message does not say what is missing"

echo "--- a failing pg_dump is recorded as failed and saves no snapshot"
db_snapshots() { restic snapshots --tag db --json | grep -o '"short_id"' | wc -l; }
before="$(db_snapshots)"
mkdir -p "$WORK/broken-bin"
printf '#!/bin/sh\necho "pg_dump: simulated failure" >&2\nexit 1\n' > "$WORK/broken-bin/pg_dump"
chmod +x "$WORK/broken-bin/pg_dump"
if PATH="$WORK/broken-bin:$PATH" backup.sh 2> /dev/null; then
  fail "backup.sh succeeded although pg_dump failed"
fi
[ "$(q "$SCRATCH_URL" "SELECT status FROM core_backuprun ORDER BY id DESC LIMIT 1")" = failed ] \
  || fail "failed pg_dump not recorded"
q "$SCRATCH_URL" "SELECT message FROM core_backuprun ORDER BY id DESC LIMIT 1" \
  | grep -q "simulated failure" || fail "the pg_dump error is not in the run's message"
[ "$(db_snapshots)" = "$before" ] || fail "a snapshot was saved from a failed pg_dump"

echo "--- forget keeps the database snapshots"
backup.sh > /dev/null
count="$(restic snapshots --tag db --json | grep -o '"short_id"' | wc -l)"
[ "$count" -ge 1 ] || fail "no db snapshot left after forget"

echo "SELFTEST OK"
