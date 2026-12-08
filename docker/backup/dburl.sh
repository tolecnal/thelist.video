# shellcheck shell=bash
# Sourced by backup.sh, restore.sh and selftest.sh.
#
# db_conn VAR URL: store URL without its password in VAR, and export the password,
# percent-decoded, as PGPASSWORD. psql and pg_dump then never see it in argv (/proc).
db_conn() {
  local scheme rest authority tail auth host user pw out hex
  scheme="${2%%://*}"
  rest="${2#*://}"
  authority="${rest%%[/?#]*}"
  tail="${rest#"$authority"}"
  printf -v "$1" '%s' "$2"
  unset PGPASSWORD
  [[ "$authority" == *@* ]] || return 0
  auth="${authority%@*}"
  host="${authority##*@}"
  [[ "$auth" == *:* ]] || return 0
  user="${auth%%:*}"
  pw="${auth#*:}"
  out=""
  while [ -n "$pw" ]; do
    if [[ "$pw" =~ ^%([0-9A-Fa-f]{2}) ]]; then
      hex="${BASH_REMATCH[1]}"
      printf -v out '%s%b' "$out" "\\x$hex"
      pw="${pw:3}"
    else
      out+="${pw:0:1}"
      pw="${pw:1}"
    fi
  done
  PGPASSWORD="$out"
  export PGPASSWORD
  printf -v "$1" '%s://%s@%s%s' "$scheme" "$user" "$host" "$tail"
}
