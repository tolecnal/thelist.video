# Nightly encrypted backups: pg_dump (matching the server's major version) and restic.
FROM postgres:19-alpine@sha256:5486f5ec5895b1865a92723024e364ed90d09f3def5380251a0523df50608baa

# restic from the upstream release, not Alpine's package: Alpine builds it with an older
# Go whose standard library Trivy flags.
ARG RESTIC_VERSION=0.20.0
# From the release's SHA256SUMS; update together with RESTIC_VERSION.
ARG RESTIC_SHA256_AMD64=0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7
ARG RESTIC_SHA256_ARM64=1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef
ARG TARGETARCH
SHELL ["/bin/ash", "-eo", "pipefail", "-c"]
# Base image packages get their security fixes before the next postgres image release.
# gosu comes with the postgres image, built with an old Go; our entrypoint never uses it.
# hadolint ignore=DL3017
RUN apk upgrade --no-cache \
 && rm /usr/local/bin/gosu \
 && if [ "$TARGETARCH" = "arm64" ]; then arch=arm64; sum="$RESTIC_SHA256_ARM64"; \
    else arch=amd64; sum="$RESTIC_SHA256_AMD64"; fi \
 && wget -qO /tmp/restic.bz2 \
    "https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}/restic_${RESTIC_VERSION}_linux_${arch}.bz2" \
 && echo "${sum}  /tmp/restic.bz2" | sha256sum -c - \
 && bunzip2 -c /tmp/restic.bz2 > /usr/local/bin/restic \
 && rm /tmp/restic.bz2 \
 && chmod 0755 /usr/local/bin/restic \
 && addgroup -g 10002 backup \
 && adduser -u 10002 -G backup -h /var/cache/restic -D -s /bin/sh backup \
 && mkdir -p /var/cache/restic \
 && chown backup:backup /var/cache/restic

COPY --chmod=0755 backup.sh restore.sh selftest.sh entrypoint.sh /usr/local/bin/
COPY --chmod=0644 dburl.sh /usr/local/bin/

ENV BACKUP_CRON="30 2 * * *" \
    MEDIA_DIR=/data/media

HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
  CMD ["pgrep", "-x", "crond"]
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["crond"]
