#!/bin/bash
set -e
echo "Running integrations service tests..."
cd /opt/app
coverage run -m pytest package/tests/ -v
coverage report
