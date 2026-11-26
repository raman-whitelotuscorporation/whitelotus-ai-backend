#!/usr/bin/env bash
set -e
exec /opt/app/.venv/bin/uvicorn package.app.main:app --host 0.0.0.0 --port 8001 --log-level info
