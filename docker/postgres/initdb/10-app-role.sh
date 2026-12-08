#!/bin/sh
# First start of a new database volume: create the app's own role (docker/postgres).
exec sh /opt/thelist/postgres/app-role.sh
