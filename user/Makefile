SHELL := /bin/bash

env:
	uv sync --all-extras

run:
	@echo "Starting user service..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8005 --reload

prod:
	@echo "Starting user service (prod)..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8005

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
	@echo "Migrations done."

migrations:
	@echo "Generating migration..."
	uv run alembic -c ./package/alembic.ini revision --autogenerate -m "${message}"

downgrade:
	uv run alembic -c ./package/alembic.ini downgrade ${level}
