#!/usr/bin/env bash
set -e
/opt/app/.venv/bin/alembic -c /opt/app/alembic.ini upgrade head
