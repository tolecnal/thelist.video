#!/bin/bash
# Run crond with BACKUP_CRON, or any other command (backup.sh, restore.sh, selftest.sh).
set -euo pipefail

ENV_FILE="${BACKUP_ENV_FILE:-/etc/backup.env}"

# busybox crond does not pass the container's environment on to jobs, so save it.
write_env() {
  umask 077
  # POSIX mode prints `export NAME="value"`; plain bash prints `declare -x`, which
  # busybox sh (the shell crond runs jobs with) cannot read.
  (set -o posix; export -p) > "$ENV_FILE"
}

if [ "${1:-}" = "write-env" ]; then
  write_env
  exit 0
fi

if [ "${1:-crond}" = "crond" ]; then
  write_env
  echo "${BACKUP_CRON} . ${ENV_FILE} && /usr/local/bin/backup.sh >> /proc/1/fd/1 2>> /proc/1/fd/2" \
    > /etc/crontabs/root
  echo "backup: scheduled '${BACKUP_CRON}'"
  exec crond -f -l 8
fi
exec "$@"
