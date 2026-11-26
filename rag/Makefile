SHELL := /bin/bash

env:
	uv sync --all-extras

run:
	@echo "Starting rag service..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8004 --reload

prod:
	@echo "Starting rag service (prod)..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8004

test:
	@echo "Running tests..."
	uv run coverage run -m pytest ${module} && \
	uv run coverage report
	@echo "Ruff lint check..."
	uvx ruff check

lint:
	uvx ruff check
