test:
	python -m pytest

lint:
	python -m ruff check .

format-check:
	python -m ruff format --check .

fixture-scan:
	python -m kalshi_scanner.cli scan --fixture tests/fixtures/contracts.json
