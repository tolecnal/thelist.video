#!/bin/bash
# Run crond with BACKUP_CRON, or any other command (backup.sh, restore.sh, selftest.sh).
set -euo pipefail

if [ "${1:-crond}" = "crond" ]; then
  # busybox crond does not pass the container's environment on to jobs.
  umask 077
  export -p > /etc/backup.env
  echo "${BACKUP_CRON} . /etc/backup.env && /usr/local/bin/backup.sh >> /proc/1/fd/1 2>> /proc/1/fd/2" \
    > /etc/crontabs/root
  echo "backup: scheduled '${BACKUP_CRON}'"
  exec crond -f -l 8
fi
exec "$@"
