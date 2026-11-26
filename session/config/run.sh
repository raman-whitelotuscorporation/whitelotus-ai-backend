#!/usr/bin/env bash
set -e
echo "Running Alembic migrations..."
/opt/app/.venv/bin/alembic -c /opt/app/alembic.ini upgrade head
echo "Migrations complete. Starting server..."
exec /opt/app/.venv/bin/python -m package.app.main
