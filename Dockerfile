# syntax=docker/dockerfile:1
# One image for the platform's Python processes. The command picks the role:
#   api      uvicorn voice_platform.api.main:create_app --factory ...   (default)
#   worker   python -m voice_platform.voice.livekit_worker start
#   migrate  python -m voice_platform.cli db-setup
# No secrets or .env files are copied in: every setting comes from the environment.

ARG PYTHON_VERSION=3.12
FROM ghcr.io/astral-sh/uv:python${PYTHON_VERSION}-bookworm-slim AS base
ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# ---- Build: dependencies first (cached), then the app itself.
FROM base AS build
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY README.md alembic.ini ./
COPY migrations ./migrations
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# ---- Runtime: no build caches, unprivileged user.
FROM base
ARG UID=10001
RUN adduser --disabled-password --gecos "" --home /app --shell /sbin/nologin --uid "${UID}" app
WORKDIR /app
COPY --from=build --chown=app:app /app /app
# onnxruntime (decides when a caller is speaking) reports its use to Microsoft unless told not to.
ENV ORT_DISABLE_TELEMETRY=1
ENV PATH="/app/.venv/bin:$PATH" \
    APP_ENV=production \
    LOG_JSON=true \
    KNOWLEDGE_DIR=/data/knowledge \
    RECORDINGS_DIR=/data/recordings
RUN mkdir -p /data/knowledge /data/recordings && chown -R app:app /data
USER app
EXPOSE 8000
# Client addresses come from the reverse proxy's X-Forwarded-For (FORWARDED_ALLOW_IPS sets
# which proxies are trusted), so per-address limits see the caller, not the proxy.
CMD ["uvicorn", "voice_platform.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header"]
