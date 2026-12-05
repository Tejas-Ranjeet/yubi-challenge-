PYTHON ?= python
IMAGE_NAME ?= yubi-challenge-ps5:latest
PERF_REPEATS ?= 10

.PHONY: run bench stress verify-audit perf sweep demo-live test lint docker

run:
	$(PYTHON) -m src.report.cli run --config configs/default.json --attacks 2

bench:
	$(PYTHON) -m src.report.cli bench --config configs/default.json --attacks 2

stress:
	$(PYTHON) -m src.report.cli stress --config configs/default.json

verify-audit:
	$(PYTHON) -m src.report.cli verify-audit

perf:
	$(PYTHON) -m scripts.perf --config configs/default.json --repeats $(PERF_REPEATS) --attacks 2

sweep:
	$(PYTHON) -m scripts.scale_sweep

demo-live:
	$(PYTHON) -m scripts.demo_live

test:
	$(PYTHON) -m pytest -v

lint:
	$(PYTHON) -m ruff check src tests scripts
	$(PYTHON) -m mypy --strict src tests scripts

docker:
	docker build -t $(IMAGE_NAME) .
	docker run --rm --network=none $(IMAGE_NAME)
