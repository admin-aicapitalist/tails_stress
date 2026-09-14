# tail_stress — common flows. `uv` drives Python, `npm` the dashboard.
SHELL := /bin/bash
MOCK_PORT ?= 8010

.PHONY: help sync test mock-up mock-down run-mock run-gemma doctor-gemma ingest web web-build fixture clean

help:
	@grep -E '^[a-z-]+:.*?##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/' | column -t -s $$'\t'

sync:            ## install everything, including the benchmarking extra
	uv sync --group bench
	cd web && npm install

test:            ## python + dashboard tests
	uv run pytest -q
	cd web && npm test

mock-up:         ## start GuideLLM's built-in mock server (no GPU, no cost)
	@uv run guidellm mock-server --host 127.0.0.1 --port $(MOCK_PORT) \
		--model mock-gemma --ttft-ms 120 --itl-ms 15 --output-tokens 64 & \
	for i in $$(seq 1 20); do sleep 1; \
		curl -sf http://127.0.0.1:$(MOCK_PORT)/v1/models >/dev/null && { echo "mock up on $(MOCK_PORT)"; exit 0; }; \
	done; echo "mock failed to start"; exit 1

mock-down:       ## stop the mock server
	@pkill -f "guidellm mock-server" && echo "stopped" || echo "not running"

run-mock:        ## benchmark the mock server
	uv run tail-stress run scenarios/mock-local.yaml

doctor-gemma:    ## preflight the Gemma 4 MaaS target (spends nothing)
	GCP_PROJECT_ID=$$(gcloud config get-value project) \
		uv run tail-stress doctor scenarios/gemma4-maas.yaml

run-gemma:       ## benchmark Gemma 4 via MaaS (bills per token)
	GCP_PROJECT_ID=$$(gcloud config get-value project) \
		uv run tail-stress run scenarios/gemma4-maas.yaml

ingest:          ## publish summaries into the dashboard
	uv run tail-stress ingest

web:             ## dashboard dev server
	cd web && npm run dev

web-build:       ## typecheck + production build
	cd web && npm run build

fixture:         ## regenerate the analyzer test fixture from a run: make fixture RUN=results/<id>
	uv run python scripts/make_fixture.py $(RUN)/guidellm/benchmarks.json tests/fixtures/benchmarks.mock.json

clean:           ## remove build output (results are kept)
	rm -rf web/dist .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
