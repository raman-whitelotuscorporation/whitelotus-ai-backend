#!/usr/bin/env bash
set -e

echo "Waiting for PostgreSQL to be ready..."
until /opt/app/.venv/bin/python -c "
import socket, os, sys
try:
    s = socket.create_connection(
        (os.getenv('POSTGRES_HOST','postgres'), int(os.getenv('POSTGRES_PORT','5432'))),
        timeout=3
    )
    s.close()
except Exception:
    sys.exit(1)
" 2>/dev/null; do
  echo "PostgreSQL not ready, retrying in 2s..."
  sleep 2
done

echo "PostgreSQL is ready. Running Alembic migrations..."
/opt/app/.venv/bin/alembic -c /opt/app/alembic.ini upgrade head
echo "Migrations complete. Starting server..."
exec /opt/app/.venv/bin/python -m package.app.main
