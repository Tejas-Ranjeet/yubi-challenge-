PYTHON ?= python
IMAGE_NAME ?= yubi-challenge-ps5:latest

.PHONY: run bench stress verify-audit test lint docker

run:
	$(PYTHON) -m src.report.cli run --config configs/default.json --attacks 2

bench:
	$(PYTHON) -m src.report.cli bench --config configs/default.json --attacks 2

stress:
	$(PYTHON) -m src.report.cli stress --config configs/default.json

verify-audit:
	$(PYTHON) -m src.report.cli verify-audit

test:
	$(PYTHON) -m pytest -v

lint:
	$(PYTHON) -m ruff check src tests
	$(PYTHON) -m mypy src tests

docker:
	docker build -t $(IMAGE_NAME) .
	docker run --rm --network=none $(IMAGE_NAME)
