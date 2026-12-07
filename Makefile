# tail_stress — common flows. `uv` drives Python, `npm` the dashboard.
SHELL := /bin/bash
MOCK_PORT ?= 8010

APP_PORT ?= 8090
# Loopback on purpose: run locally the app has no login. Reach it remotely over
# an SSH tunnel (see README) rather than widening this.
APP_HOST ?= 127.0.0.1

.PHONY: help app sync test mock-up mock-down run-mock run-gemma doctor-gemma ingest web web-build fixture clean deploy open-dashboard logs grant-access serve secrets-put secrets-list

help:
	@grep -E '^[a-z-]+:.*?##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/' | column -t -s $$'\t'

sync:            ## install everything, including the benchmarking extra
	uv sync --group bench --group server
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

decay-gemma:     ## measure prefix-cache survival on Gemma 4 MaaS (bills per token)
	GCP_PROJECT_ID=$$(gcloud config get-value project) \
		uv run tail-stress decay --model google/gemma-4-26b-a4b-it-maas \
			--provider vertex --region global --gaps 0,30,60,120,240,300,360 \
			--out results/decay-gemma.json

decay-claude:    ## measure prefix-cache survival on Claude via Vertex (needs quota)
	GCP_PROJECT_ID=$$(gcloud config get-value project) \
		uv run tail-stress decay --model claude-haiku-4-5 \
			--provider anthropic_vertex --region europe-west1 --ttl 5m \
			--out results/decay-claude.json

ingest:          ## publish summaries into the dashboard
	uv run tail-stress ingest

web:             ## dashboard dev server
	cd web && npm run dev

web-build:       ## typecheck + production build
	cd web && npm run build

fixture:         ## regenerate the analyzer test fixture from a run: make fixture RUN=results/<id>
	uv run python scripts/make_fixture.py $(RUN)/guidellm/benchmarks.json tests/fixtures/benchmarks.mock.json

REGION  ?= us-central1
SERVICE ?= tail-stress

deploy:          ## build + deploy dashboard and live console to Cloud Run
	uv run tail-stress ingest
	gcloud run deploy $(SERVICE) --source . \
		--project=$$(gcloud config get-value project) --region=$(REGION) \
		--no-allow-unauthenticated --port=8080 --memory=1Gi --timeout=900 \
		--min-instances=0 --max-instances=3 \
		--set-env-vars=GCP_PROJECT_ID=$$(gcloud config get-value project),TAIL_STRESS_ALLOWED_SECRETS=cloudflare-api-token --quiet

open-dashboard:  ## print the dashboard URL (sign in with Google via IAP)
	@gcloud run services describe $(SERVICE) --region=$(REGION) \
		--project=$$(gcloud config get-value project) --format='value(status.url)'
	@echo "Sign in with a Google account holding roles/iap.httpsResourceAccessor."

grant-access:    ## let another account in: make grant-access EMAIL=them@example.com
	gcloud projects add-iam-policy-binding $$(gcloud config get-value project) \
		--member="user:$(EMAIL)" --role=roles/iap.httpsResourceAccessor --condition=None

secrets-put:     ## store a credential: make secrets-put NAME=cloudflare-api-token VALUE=xxx
	@test -n "$(NAME)" || { echo "NAME= is required"; exit 1; }
	@gcloud secrets describe $(NAME) --project=$$(gcloud config get-value project) >/dev/null 2>&1 \
		|| gcloud secrets create $(NAME) --replication-policy=automatic \
			--labels=app=tail-stress --project=$$(gcloud config get-value project)
	@printf '%s' '$(VALUE)' | gcloud secrets versions add $(NAME) --data-file=- \
		--project=$$(gcloud config get-value project)
	@echo "Grant access with: make secrets-grant NAME=$(NAME) SA=<service account email>"

secrets-grant:   ## allow one account to read one secret: make secrets-grant NAME=x SA=y
	gcloud secrets add-iam-policy-binding $(NAME) --member="serviceAccount:$(SA)" \
		--role=roles/secretmanager.secretAccessor --project=$$(gcloud config get-value project)

secrets-list:    ## show stored tail_stress credentials (names only, never values)
	@gcloud secrets list --filter="labels.app=tail-stress" \
		--format="table(name,createTime.date('%Y-%m-%d'),labels.kind)" \
		--project=$$(gcloud config get-value project)

app:             ## build the UI and launch dashboard + live console on http://localhost:$(APP_PORT) (no cloud needed)
	cd web && npm install --no-audit --no-fund && npm run build
	TAIL_STRESS_STATIC=$(CURDIR)/web/dist uv run uvicorn tail_stress.server.app:app \
		--host $(APP_HOST) --port $(APP_PORT)

serve:           ## like `app`, but with hot reload and your gcloud project as the default
	TAIL_STRESS_STATIC=$(CURDIR)/web/dist GCP_PROJECT_ID=$$(gcloud config get-value project 2>/dev/null) \
		uv run uvicorn tail_stress.server.app:app --reload --host $(APP_HOST) --port $(APP_PORT)

logs:            ## tail Cloud Run logs
	gcloud run services logs tail $(SERVICE) --region=$(REGION) \
		--project=$$(gcloud config get-value project)

clean:           ## remove build output (results are kept)
	rm -rf web/dist .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
