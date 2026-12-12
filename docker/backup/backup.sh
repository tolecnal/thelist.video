#!/bin/bash
# Back up the database and media into the restic repository, and record the run in
# core_backuprun so the admin dashboard can show it. Exits non-zero on any failure.
set -euo pipefail

: "${DATABASE_URL:?}"
MEDIA_DIR="${MEDIA_DIR:-/data/media}"
HOST="${BACKUP_HOST:-thelist}"  # fixed: container hostnames change on every recreate
ERR="$(mktemp)"
RUN_ID=""

# shellcheck source=dburl.sh
source "$(dirname "$0")/dburl.sh"
db_conn DB_CONN "$DATABASE_URL"

sql() { psql "$DB_CONN" -qtAX -v ON_ERROR_STOP=1 "$@"; }

finish() {
  status=$?
  if [ -n "$RUN_ID" ] && [ "$status" -ne 0 ]; then
    msg="$(tail -n 40 "$ERR" | tr -d '\000' | cut -c 1-200)"
    printf "UPDATE core_backuprun SET status = 'failed', finished_at = now(), message = :'msg' WHERE id = :id;\n" \
      | sql -v msg="${msg:-exit status $status}" -v id="$RUN_ID" || true
    echo "backup: FAILED (run $RUN_ID)" >&2
    cat "$ERR" >&2
  fi
  rm -f "$ERR"
  exit "$status"
}
trap 'exit 143' TERM
trap 'exit 130' INT
trap finish EXIT

RUN_ID="$(sql -c "INSERT INTO core_backuprun (started_at, status, message) VALUES (now(), 'running', '') RETURNING id")"
echo "backup: run $RUN_ID started"

# Checked after the run is recorded, so an unconfigured backup shows up as a failed run
# on the admin dashboard instead of failing every night without a trace.
if [ -z "${RESTIC_REPOSITORY:-}" ] || [ -z "${RESTIC_PASSWORD:-}" ]; then
  echo "backup: not configured: set RESTIC_REPOSITORY and RESTIC_PASSWORD (docs/ops/backups.md)" >> "$ERR"
  exit 1
fi

rc=0
restic cat config > /dev/null 2>>"$ERR" || rc=$?
if [ "$rc" -eq 10 ]; then
  : > "$ERR"
  restic init 2>>"$ERR"
elif [ "$rc" -ne 0 ]; then
  exit "$rc"
fi

# --stdin-from-command: if pg_dump fails, restic saves no snapshot and fails too.
summary="$(restic backup --json --host "$HOST" --tag db --stdin-filename db.dump \
  --stdin-from-command -- pg_dump -Fc "$DB_CONN" 2>>"$ERR" | grep '"message_type":"summary"')"
db_bytes="$(printf '%s' "$summary" | grep -o '"total_bytes_processed":[0-9]*' | cut -d: -f2)"

mkdir -p "$MEDIA_DIR"
# media/thumbs holds search thumbnails: a cache, fetched again from TMDB on demand.
restic backup --host "$HOST" --tag media --exclude "$MEDIA_DIR/thumbs" "$MEDIA_DIR" \
  > /dev/null 2>>"$ERR"

# One snapshot per day for 30 days (the privacy policy promises 30), grouped by tag
# only, so snapshots made under another hostname age out too. Two --tag flags mean
# "db OR media"; one "db,media" flag would mean both, i.e. nothing.
restic forget --keep-within-daily 30d --group-by tags --prune --tag db --tag media \
  > /dev/null 2>>"$ERR"

printf "UPDATE core_backuprun SET status = 'success', finished_at = now(), db_bytes = :bytes WHERE id = :id;\n" \
  | sql -v bytes="${db_bytes:-0}" -v id="$RUN_ID"
echo "backup: run $RUN_ID OK (${db_bytes:-0} database bytes)"
