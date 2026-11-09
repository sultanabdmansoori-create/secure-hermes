PY ?= .venv/bin/python

.PHONY: setup up down test test-live run portal smoke stress eval eval-quick eval-attachments load docker hermes-demo hermes-chat hermes-ui diagrams clean

setup:            ## create the venv and install pinned dependencies
	uv venv --python 3.12 .venv
	VIRTUAL_ENV=.venv uv pip install -r requirements.lock
	VIRTUAL_ENV=.venv uv pip install -e . --no-deps
	@test -f .env || (cp .env.example .env && echo "created .env from .env.example: fill in the keys")

up:               ## start gateway + Hermes API server + portal, then open http://127.0.0.1:8080
	scripts/up.sh

down:             ## stop what `make up` started
	scripts/down.sh

test:             ## offline tests (fakes for Core42/Foundry; no network, no model download)
	$(PY) -m pytest

test-live:        ## tests that call the real Core42 + Azure Foundry endpoints and load GLiNER
	$(PY) -m pytest -m live -v

run:              ## start only the gateway on 127.0.0.1:8787
	$(PY) -m secure_hermes.app

portal:           ## start only the portal (needs SH_PORTAL_SESSION and a Hermes API server; `make up` does both)
	.venv/bin/secure-hermes-portal

smoke:            ## one EN streamed + one AR request through a running gateway
	$(PY) scripts/smoke.py

stress:           ## end-to-end stress test through portal + Hermes agent + gateway (needs `make up`)
	$(PY) scripts/stress.py --concurrency 1
	$(PY) scripts/stress.py --concurrency 4 --repeat 3

eval:             ## full 96-item evaluation (real endpoints; about 2 minutes)
	$(PY) scripts/evaluate.py --concurrency 4

eval-quick:       ## 16-item evaluation
	$(PY) scripts/evaluate.py --limit 16 --concurrency 4

eval-attachments: ## attachments: 48 memos x 6 file formats through the real pipeline (~15 min)
	$(PY) scripts/evaluate_attachments.py --per-lang 24 --concurrency 4

load:             ## NFR4 load test: 20 sessions, 1 req/s, 30 minutes (needs a running gateway)
	$(PY) scripts/loadtest.py --sessions 20 --rate 1 --minutes 30 --pid $$(lsof -ti tcp:8787 -sTCP:LISTEN)

docker:           ## build and start the containerised gateway
	docker compose up --build -d

hermes-demo:      ## ask the real Hermes Agent one question through the gateway (needs a running gateway)
	scripts/hermes_demo.sh

hermes-chat:      ## interactive Hermes Agent chat in the terminal through the gateway (needs a running gateway)
	scripts/hermes_chat.sh

hermes-ui:        ## Hermes Agent's own web dashboard + chat on :9119, pinned to the gateway (alternative UI)
	scripts/hermes_ui.sh

diagrams:         ## render docs/diagrams/*.mmd to SVG and PNG (needs mermaid-cli)
	for n in components state-machine sequence; do \
	  mmdc -q -i docs/diagrams/$$n.mmd -o docs/diagrams/$$n.svg -b white; \
	  mmdc -q -i docs/diagrams/$$n.mmd -o docs/diagrams/$$n.png -b white -s 2; \
	done

clean:
	rm -rf .pytest_cache var/*.db results/pilot
