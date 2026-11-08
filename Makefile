PY ?= .venv/bin/python

.PHONY: setup test test-live run smoke eval eval-quick docker hermes-demo clean

setup:            ## create the venv and install pinned dependencies
	uv venv --python 3.12 .venv
	VIRTUAL_ENV=.venv uv pip install -r requirements.lock
	VIRTUAL_ENV=.venv uv pip install -e . --no-deps
	@test -f .env || (cp .env.example .env && echo "created .env from .env.example: fill in the keys")

test:             ## offline tests (fakes for Core42/Foundry; no network, no model download)
	$(PY) -m pytest

test-live:        ## tests that call the real Core42 + Azure Foundry endpoints and load GLiNER
	$(PY) -m pytest -m live -v

run:              ## start the gateway on 127.0.0.1:8787
	$(PY) -m secure_hermes.app

smoke:            ## one EN streamed + one AR request through a running gateway
	$(PY) scripts/smoke.py

eval:             ## full 96-item evaluation (real endpoints; ~10 min)
	$(PY) scripts/evaluate.py --concurrency 4

eval-quick:       ## 16-item evaluation
	$(PY) scripts/evaluate.py --limit 16 --concurrency 4

docker:           ## build and start the containerised gateway
	docker compose up --build -d

hermes-demo:      ## ask the real Hermes Agent a question through the gateway (needs `make run`)
	scripts/hermes_demo.sh

clean:
	rm -rf .pytest_cache var/*.db results/pilot
