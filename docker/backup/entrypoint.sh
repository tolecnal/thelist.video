#!/bin/bash
# Run crond with BACKUP_CRON, or any other command (backup.sh, restore.sh, selftest.sh).
set -euo pipefail

ENV_FILE="${BACKUP_ENV_FILE:-/etc/backup.env}"

# busybox crond does not pass the container's environment on to jobs, so save only the
# variables backup.sh actually needs (never app secrets if any were ever injected).
write_env() {
  umask 077
  : > "$ENV_FILE"
  local var
  for var in $(compgen -e); do
    case "$var" in
      DATABASE_URL|MEDIA_DIR|BACKUP_HOST|RESTIC_*|AWS_*|B2_*|AZURE_*|GOOGLE_PROJECT_ID|GOOGLE_APPLICATION_CREDENTIALS|PG*)
        local val="${!var}"
        printf "export %s='%s'\n" "$var" "${val//\'/\'\\\'\'}" >> "$ENV_FILE"
        ;;
    esac
  done
  if id -u backup > /dev/null 2>&1; then
    chown backup:backup "$ENV_FILE"
  fi
}

if [ "${1:-}" = "write-env" ]; then
  write_env
  exit 0
fi

if [ "${1:-crond}" = "crond" ]; then
  write_env
  if id -u backup > /dev/null 2>&1; then
    echo "${BACKUP_CRON} su -s /bin/sh backup -c \". '${ENV_FILE}' && /usr/local/bin/backup.sh\" >> /proc/1/fd/1 2>> /proc/1/fd/2" \
      > /etc/crontabs/root
  else
    echo "${BACKUP_CRON} . '${ENV_FILE}' && /usr/local/bin/backup.sh >> /proc/1/fd/1 2>> /proc/1/fd/2" \
      > /etc/crontabs/root
  fi
  echo "backup: scheduled '${BACKUP_CRON}'"
  exec crond -f -l 8
fi
exec "$@"
