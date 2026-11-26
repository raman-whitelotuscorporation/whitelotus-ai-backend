# syntax=docker/dockerfile:1
# ── Stage 1: builder ──────────────────────────────────────────────────────────
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
ENV UV_COMPILE_BYTECODE=0 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 UV_HTTP_TIMEOUT=300

ARG APP_DIR=user
WORKDIR /opt/app

COPY ./${APP_DIR}/pyproject.toml .
COPY ./${APP_DIR}/uv.lock* .
COPY ./sharedlib ../sharedlib

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev --no-editable \
    2>/dev/null || uv sync --no-dev --no-editable

COPY ./${APP_DIR}/package /opt/app/package
COPY ./${APP_DIR}/config  /opt/app/config

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable \
    2>/dev/null || uv sync --no-dev --no-editable

# ── Stage 2: prod ─────────────────────────────────────────────────────────────
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS prod
ENV PYTHONUNBUFFERED=1
ARG APP_DIR=user

WORKDIR /opt/app

RUN useradd -m appuser \
    && mkdir -p /opt/app \
    && chown appuser /opt/app

COPY --from=builder --chown=appuser /opt/app/.venv  .venv
COPY --from=builder --chown=appuser /opt/app/package ./package

COPY --chown=appuser ./${APP_DIR}/package/alembic.ini alembic.ini
COPY --chown=appuser ./${APP_DIR}/config/run.sh     run.sh
COPY --chown=appuser ./${APP_DIR}/config/migrate.sh migrate.sh

RUN find /opt/app -name "*.sh" -exec sed -i 's/\r$//' {} + \
    && chmod +x /opt/app/*.sh

USER appuser
ENV PATH="/opt/app/.venv/bin:$PATH"

# The user service is a RabbitMQ worker, not an HTTP server. Its run.sh starts
# package.app.main only after the database migrations have completed.
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD grep -q '[p]ackage[.]app[.]main' /proc/*/cmdline 2>/dev/null || exit 1

CMD ["/opt/app/run.sh"]
