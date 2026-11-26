SHELL := /bin/bash

env:
	uv sync --all-extras

run:
	@echo "Starting chat service..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8001 --reload

prod:
	@echo "Starting chat service (prod)..."
	uv run uvicorn package.app.main:app --host 0.0.0.0 --port 8001

test:
	@echo "Running tests..."
	uv run coverage run -m pytest ${module} && \
	uv run coverage report
	@echo "Ruff lint check..."
	uvx ruff check

lint:
	uvx ruff check
