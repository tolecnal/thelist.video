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
SNAPSHOT="${1:-latest}"
TARGET="${RESTORE_TARGET:-/}"

echo "restore: database from snapshot $SNAPSHOT"
restic dump --tag db "$SNAPSHOT" /db.dump \
  | pg_restore --clean --if-exists --no-owner --exit-on-error -d "$RESTORE_DATABASE_URL"

echo "restore: media from snapshot $SNAPSHOT into $TARGET"
restic restore "$SNAPSHOT" --tag media --target "$TARGET"
echo "restore: done"
