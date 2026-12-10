# syntax=docker/dockerfile:1

# ---- Stage 1: compile Tailwind CSS with the standalone CLI (no Node in the final image)
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS css
ARG TAILWIND_VERSION=4.3.5
# From the release's sha256sums.txt; update together with TAILWIND_VERSION.
ARG TAILWIND_SHA256_X64=e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc
ARG TAILWIND_SHA256_ARM64=ffcd0d21dbd7c605dc12743ff0c0b47debc963c86b399674084c1c8f2c96ecad
ARG TARGETARCH
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && if [ "$TARGETARCH" = "arm64" ]; then arch=arm64; sum="$TAILWIND_SHA256_ARM64"; \
    else arch=x64; sum="$TAILWIND_SHA256_X64"; fi \
 && curl -fsSLo /usr/local/bin/tailwindcss \
    "https://github.com/tailwindlabs/tailwindcss/releases/download/v${TAILWIND_VERSION}/tailwindcss-linux-${arch}" \
 && echo "${sum}  /usr/local/bin/tailwindcss" | sha256sum -c - \
 && chmod +x /usr/local/bin/tailwindcss
WORKDIR /src
COPY assets ./assets
COPY src ./src
RUN tailwindcss -i assets/css/input.css -o /out/app.css --minify

# ---- Stage 2: install dependencies and the app into a virtualenv, collect static files
FROM python:3.15-alpine3.24@sha256:6d811cca8d599894dd62ad7aec7e6884e46aeaf75e8d0204ca80f54f2742905a AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first: this layer is cached until uv.lock changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY --from=css /out/app.css ./src/thelist/static/css/app.css
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable \
 # The UI is English-only (LANGUAGES in settings): drop Django's other translations (~30 MB).
 && find /app/.venv/lib/python3.15/site-packages/django -mindepth 1 -type d -path '*/locale/*' \
      -prune ! -name en ! -name __pycache__ -exec rm -rf {} +
COPY manage.py ./
RUN SECRET_KEY=build-only DATABASE_URL=postgres://build@localhost/build ALLOWED_HOSTS=build \
    FIELD_ENCRYPTION_KEYS=YnVpbGQtb25seS1ub3QtYS1yZWFsLWtleS0wMDAwMDA= \
    TMDB_READ_TOKEN=build-only \
    STATIC_ROOT=/app/staticfiles /app/.venv/bin/python manage.py collectstatic --noinput

# ---- Stage 3: runtime
FROM python:3.15-alpine3.24@sha256:6d811cca8d599894dd62ad7aec7e6884e46aeaf75e8d0204ca80f54f2742905a AS runtime
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STATIC_ROOT=/app/staticfiles \
    MEDIA_ROOT=/data/media
# Patch OS packages; drop pip/ensurepip (not needed at runtime, and their vendored libs carry CVEs).
# hadolint ignore=DL3017,DL3018
RUN apk upgrade --no-cache \
 && python -m pip uninstall -y --root-user-action=ignore pip \
 && rm -rf /usr/local/lib/python3.15/ensurepip \
 && addgroup -g 10001 app \
 && adduser -u 10001 -G app -H -D -s /sbin/nologin app \
 && mkdir -p /data/media \
 && chown app:app /data/media
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/staticfiles /app/staticfiles
COPY --chmod=0444 manage.py ./
COPY --chmod=0555 docker/entrypoint.sh ./
USER 10001:10001
LABEL org.opencontainers.image.title="thelist.video" \
      org.opencontainers.image.description="Curated movie lists powered by TMDB" \
      org.opencontainers.image.licenses="Apache-2.0"
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["app"]
