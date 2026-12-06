# Nightly encrypted backups: pg_dump (matching the server's major version) and restic.
FROM postgres:19-alpine

RUN apk add --no-cache restic=0.18.1-r9

COPY --chmod=0755 backup.sh restore.sh selftest.sh entrypoint.sh /usr/local/bin/

ENV BACKUP_CRON="30 2 * * *" \
    MEDIA_DIR=/data/media

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["crond"]
