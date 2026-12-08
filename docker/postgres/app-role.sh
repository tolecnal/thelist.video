#!/bin/sh
# Create or update the app's own database role and give it the app's database
# (app-role.sql). Runs by itself on a new database volume (initdb/10-app-role.sh). For an
# existing database, run it once by hand: see docs/ops/database-roles.md.
set -eu

: "${APP_DB_PASSWORD:?set APP_DB_PASSWORD in .env}"
app_user="${APP_DB_USER:-thelist_app}"
db="${POSTGRES_DB:-${POSTGRES_USER:-postgres}}"

# The password goes in through psql's stdin, never on a command line.
psql -v ON_ERROR_STOP=1 -q --username "${POSTGRES_USER:-postgres}" --dbname "$db" \
  -v app_user="$app_user" -v app_password="$APP_DB_PASSWORD" <<'SQL'
SET thelist.app_user = :'app_user';
SET thelist.app_password = :'app_password';
\i /opt/thelist/postgres/app-role.sql
SQL
echo "app-role: $app_user owns database $db"
