SHELL := /bin/bash

env:
	uv sync --all-extras

run:
	@echo "Starting session service..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8002 --reload

prod:
	@echo "Starting session service (prod)..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8002

test:
	@echo "Running tests..."
	uv run coverage run -m pytest ${module} && \
	uv run coverage report
	@echo "Ruff lint check..."
	uvx ruff check

lint:
	uvx ruff check

migrate:
	@echo "Running migrations..."
	uv run alembic -c ./package/alembic.ini upgrade head

migrations:
	@echo "Generating migration..."
	uv run alembic -c ./package/alembic.ini revision --autogenerate -m "${message}"

backfill-plugin-tenants:
	@echo "Backfilling tenant ownership for existing plugin data..."
	uv run python ./scripts/backfill_plugin_tenants.py
