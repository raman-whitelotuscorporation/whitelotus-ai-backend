#!/usr/bin/env bash
set -e
/opt/app/.venv/bin/coverage run -m pytest && /opt/app/.venv/bin/coverage report
