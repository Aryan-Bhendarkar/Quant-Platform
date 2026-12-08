# Linux/CI entry points. On Windows use scripts\windows\check.ps1 (same steps).
.PHONY: setup check lint type test test-leakage golden

setup:
	uv sync --all-groups
	uv run pre-commit install

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests

type:
	uv run mypy

test:
	uv run pytest -q

check: lint type test

test-leakage:
	uv run pytest -q -m leakage

golden:
	uv run pytest -q -m golden
