.PHONY: test lint check demo

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

check: lint test

# The judge path arrives with WP-21.
demo:
	uv run contextproof demo run
