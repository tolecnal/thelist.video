#!/bin/sh
# Container roles: app (default), worker, manage <args>, or any other command.
set -eu

role="${1:-app}"
[ "$#" -gt 0 ] && shift

case "$role" in
  app)
    python manage.py migrate_locked
    exec granian --interface asginl --host 0.0.0.0 --port 8000 \
      --workers "${WEB_WORKERS:-2}" thelist.asgi:application
    ;;
  worker)
    exec python manage.py procrastinate worker
    ;;
  manage)
    exec python manage.py "$@"
    ;;
  *)
    exec "$role" "$@"
    ;;
esac
