#!/bin/bash
# Restore the database (and media) from a restic snapshot. Destructive: it replaces what
# is in RESTORE_DATABASE_URL. See docs/ops/backups.md.
set -euo pipefail

if [ "${RESTORE_CONFIRM:-}" != "yes" ]; then
  echo "restore: refusing to run. This REPLACES the database in RESTORE_DATABASE_URL" >&2
  echo "and the media files. Set RESTORE_CONFIRM=yes to go ahead." >&2
  exit 2
fi
: "${RESTORE_DATABASE_URL:?}" "${RESTIC_REPOSITORY:?}" "${RESTIC_PASSWORD:?}"
# The database and the media are separate snapshots with separate ids.
if [ "$#" -eq 0 ]; then
  DB_SNAPSHOT=latest MEDIA_SNAPSHOT=latest
elif [ "$#" -eq 2 ]; then
  DB_SNAPSHOT="$1" MEDIA_SNAPSHOT="$2"
else
  echo "usage: restore.sh [<db-snapshot-id> <media-snapshot-id>]  (default: latest of each)" >&2
  exit 2
fi
TARGET="${RESTORE_TARGET:-/}"

# Strip password out of RESTORE_DATABASE_URL into PGPASSWORD so credentials stay out of argv.
_rest="${RESTORE_DATABASE_URL#*://}"
if [[ "$_rest" == *@* ]]; then
  _auth="${_rest%%@*}"
  _hostpart="${_rest#*@}"
  if [[ "$_auth" == *:* ]]; then
    export PGPASSWORD="${_auth#*:}"
    RESTORE_CONN="${RESTORE_DATABASE_URL%%://*}://${_auth%%:*}@${_hostpart}"
  else
    RESTORE_CONN="$RESTORE_DATABASE_URL"
  fi
else
  RESTORE_CONN="$RESTORE_DATABASE_URL"
fi

# Check both snapshots before changing anything.
for pair in "db:$DB_SNAPSHOT" "media:$MEDIA_SNAPSHOT"; do
  tag="${pair%%:*}" snap="${pair#*:}"
  if ! restic snapshots --tag "$tag" --json "$snap" 2> /dev/null | grep -q '"short_id"'; then
    echo "restore: no $tag snapshot '$snap' (see: restic snapshots --tag $tag)" >&2
    exit 2
  fi
done

echo "restore: database from snapshot $DB_SNAPSHOT"
restic dump --tag db "$DB_SNAPSHOT" /db.dump \
  | pg_restore --clean --if-exists --no-owner --exit-on-error -d "$RESTORE_CONN"

echo "restore: media from snapshot $MEDIA_SNAPSHOT into $TARGET"
restic restore "$MEDIA_SNAPSHOT" --tag media --target "$TARGET"
echo "restore: done"
