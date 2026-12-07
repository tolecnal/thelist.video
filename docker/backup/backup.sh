#!/bin/bash
# Back up the database and media into the restic repository, and record the run in
# core_backuprun so the admin dashboard can show it. Exits non-zero on any failure.
set -euo pipefail

: "${DATABASE_URL:?}" "${RESTIC_REPOSITORY:?}" "${RESTIC_PASSWORD:?}"
MEDIA_DIR="${MEDIA_DIR:-/data/media}"
HOST="${BACKUP_HOST:-thelist}"  # fixed: container hostnames change on every recreate
ERR="$(mktemp)"
RUN_ID=""

# Strip password out of DATABASE_URL into PGPASSWORD so credentials never appear in argv (/proc).
_rest="${DATABASE_URL#*://}"
if [[ "$_rest" == *@* ]]; then
  _auth="${_rest%%@*}"
  _hostpart="${_rest#*@}"
  if [[ "$_auth" == *:* ]]; then
    export PGPASSWORD="${_auth#*:}"
    DB_CONN="${DATABASE_URL%%://*}://${_auth%%:*}@${_hostpart}"
  else
    DB_CONN="$DATABASE_URL"
  fi
else
  DB_CONN="$DATABASE_URL"
fi

sql() { psql "$DB_CONN" -qtAX -v ON_ERROR_STOP=1 "$@"; }

finish() {
  status=$?
  if [ -n "$RUN_ID" ] && [ "$status" -ne 0 ]; then
    msg="$(tail -c 2000 "$ERR")"
    printf "UPDATE core_backuprun SET status = 'failed', finished_at = now(), message = :'msg' WHERE id = :id;\n" \
      | sql -v msg="${msg:-exit status $status}" -v id="$RUN_ID" || true
    echo "backup: FAILED (run $RUN_ID)" >&2
    cat "$ERR" >&2
  fi
  rm -f "$ERR"
  exit "$status"
}
trap finish EXIT

RUN_ID="$(sql -c "INSERT INTO core_backuprun (started_at, status, message) VALUES (now(), 'running', '') RETURNING id")"
echo "backup: run $RUN_ID started"

restic cat config > /dev/null 2>>"$ERR" || restic init 2>>"$ERR"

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
