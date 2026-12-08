# shellcheck shell=bash
# Sourced by backup.sh and restore.sh.
#
# db_conn VAR URL: store URL without its password in VAR, and export the password,
# percent-decoded, as PGPASSWORD. psql and pg_dump then never see it in argv (/proc).
db_conn() {
  local rest auth user pw
  rest="${2#*://}"
  printf -v "$1" '%s' "$2"
  [[ "$rest" == *@* ]] || return 0
  auth="${rest%%@*}"
  [[ "$auth" == *:* ]] || return 0
  user="${auth%%:*}"
  pw="${auth#*:}"
  pw="${pw//\\/\\\\}"  # keep backslashes literal for %b
  printf -v PGPASSWORD '%b' "${pw//%/\\x}"
  export PGPASSWORD
  printf -v "$1" '%s://%s@%s' "${2%%://*}" "$user" "${rest#*@}"
}
