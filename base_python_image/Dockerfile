# Base Python image used by all Whitelotus AI services
# Provides: uv, Python 3.12, common system deps
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=0 \
    UV_LINK_MODE=copy

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    dos2unix \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/app
