#!/usr/bin/env bash
set -e
echo "Starting Integrations service..."
exec /opt/app/.venv/bin/uvicorn package.app.main:app --host 0.0.0.0 --port 8006 --log-level info
