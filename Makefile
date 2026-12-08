PY ?= .venv/bin/python

.PHONY: clean-room setup models hermes-install skills webui-install webui-setup demo-files up up-offline adversarial down device-model test test-live lint format typecheck coverage check sast audit-deps sbom run portal smoke stress e2e-artifacts scenarios evidence eval eval-quick eval-attachments eval-levels eval-precision load docker hermes-demo hermes-chat hermes-ui diagrams report submission clean

setup:            ## create the venv and install pinned dependencies (CPU-only PyTorch, as in CI and Docker)
	uv venv --python 3.12 .venv
	VIRTUAL_ENV=.venv uv pip install -r requirements.lock \
	  --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
	VIRTUAL_ENV=.venv uv pip install -e . --no-deps
	$(PY) scripts/init_env.py

models:           ## download GLiNER and Whisper once (about 2 GB); the gateway then runs with HF_HUB_OFFLINE=1
	HF_HUB_OFFLINE=0 $(PY) -c "from gliner import GLiNER; GLiNER.from_pretrained('urchade/gliner_multi_pii-v1'); \
	  from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')"

hermes-install:   ## install Hermes Agent at the pinned commit (v0.14.0) from its own uv.lock
	scripts/install_hermes.sh

webui-install:    ## install Open WebUI 0.13.5, the multi-user front end (ADR-32), into its own env .venv-webui
	uv venv --python 3.12 .venv-webui
	UV_HTTP_TIMEOUT=600 VIRTUAL_ENV=.venv-webui uv pip install "open-webui==0.13.5"

webui-setup:      ## re-install the Secure Hermes functions and models into a running Open WebUI
	$(PY) scripts/webui_setup.py

up:               ## start the on-device model (if present) + gateway + Hermes API server + portal + Open WebUI; open http://127.0.0.1:8090
	scripts/up.sh

up-offline:       ## the same stack with SIMULATED models (no Core42 / Foundry keys needed; see secure_hermes/offline.py)
	SH_OFFLINE=1 scripts/up.sh

down:             ## stop what `make up` started
	scripts/down.sh

skills:           ## install the agent's skills into var/skills: 8 of github.com/anthropics/skills (pinned) + secure-files (ADR-35)
	scripts/install_skills.sh

device-model:     ## start only the on-device model for strict Sovereign turns (ADR-33; llama.cpp + models/Qwen3.5-9B-Q4_K_M.gguf)
	scripts/device_model.sh start

demo-files:       ## synthetic sample files for the demo (labelled Word, spreadsheet, CSV, scan, photo, Arabic) in var/demo
	$(PY) scripts/demo_files.py

test:             ## offline tests (fakes for Core42/Foundry; no network, no model download)
	$(PY) -m pytest

test-live:        ## tests that call the real Core42 + Azure Foundry endpoints and load GLiNER
	$(PY) -m pytest -m live -v

lint:             ## ruff lint and format check (rules and exceptions in pyproject.toml), and actionlint on the CI workflow
	$(PY) -m ruff check secure_hermes tests scripts
	$(PY) -m ruff format --check secure_hermes tests scripts
	$(dir $(PY))actionlint .github/workflows/*.yml

format:           ## apply ruff's formatter
	$(PY) -m ruff format secure_hermes tests scripts

typecheck:        ## mypy on the package (settings, and the modules not yet checked, in pyproject.toml)
	$(PY) -m mypy

coverage:         ## offline tests with line coverage of the secure_hermes package
	$(PY) -m pytest --cov --cov-report=term

check: lint typecheck test  ## lint, types, then the offline tests (CI also runs sast, audit-deps, sbom and gitleaks)

sast:             ## Semgrep's Python rules on the package and scripts; fails on any finding (own venv .venv-sast: Semgrep pins mcp 1.x)
	uv venv --allow-existing --python 3.12 .venv-sast
	VIRTUAL_ENV=.venv-sast uv pip install -r requirements-semgrep.lock
	mkdir -p var/supply-chain
	.venv-sast/bin/semgrep scan --config p/python --metrics off --disable-version-check --error \
	  --json-output var/supply-chain/semgrep.json secure_hermes scripts

audit-deps:       ## CVE scan of both lock files (pip-audit against OSV); fails on a critical one; report in var/supply-chain
	$(PY) scripts/audit_deps.py --json var/supply-chain/audit.json requirements-runtime.lock requirements.lock

sbom:             ## CycloneDX SBOM of what the container installs (requirements-runtime.lock) in var/supply-chain
	mkdir -p var/supply-chain
	$(PY) -m cyclonedx_py requirements requirements-runtime.lock --pyproject pyproject.toml \
	  --output-reproducible --output-format JSON --output-file var/supply-chain/sbom-runtime.cdx.json

run:              ## start only the gateway on 127.0.0.1:8787
	$(PY) -m secure_hermes.app

portal:           ## start only the portal (needs SH_PORTAL_SESSION and a Hermes API server; `make up` does both)
	.venv/bin/secure-hermes-portal

smoke:            ## one EN streamed + one AR request through a running gateway
	$(PY) scripts/smoke.py

stress:           ## end-to-end stress test through portal + Hermes agent + gateway (needs `make up`)
	$(PY) scripts/stress.py --concurrency 1
	$(PY) scripts/stress.py --concurrency 4 --repeat 3

adversarial:      ## attacks: evasive layouts, injection, isolation, malformed input and files, concurrency, outages (needs `make up`)
	$(PY) scripts/adversarial.py

e2e-artifacts:    ## files in (uploads, agent reads, inline image) and out (agent-written files), end to end (needs `make up`)
	$(PY) scripts/e2e_artifacts.py --concurrency 1
	$(PY) scripts/e2e_artifacts.py --concurrency 3 --skip inline-image

scenarios:        ## multi-user scenarios via the portal's service API: hidden content, multi-turn, encodings, agent folders, cross-user, outages, the Open WebUI pipe (needs `make up`; ~2 min)
	$(PY) scripts/scenarios.py --concurrency 4

clean-room:       ## install from a clean copy into an empty folder, then lint and test there (log in results/)
	scripts/clean_room.sh

evidence:         ## every evaluation of docs/EVALUATION.md §0 in sequence (needs `make up`; ~1 h 15 min)
	scripts/evidence.sh

eval:             ## full 96-item evaluation (real endpoints; about 3 minutes)
	$(PY) scripts/evaluate.py --concurrency 4

eval-quick:       ## 16-item evaluation
	$(PY) scripts/evaluate.py --limit 16 --concurrency 4

eval-attachments: ## attachments: 48 memos x 6 file formats through the real pipeline (~15 min)
	$(PY) scripts/evaluate_attachments.py --per-lang 24 --concurrency 4

eval-precision:   ## span precision (over-masking) on the 96 EXP-1 memos; nothing goes to the cloud (~1 min)
	$(PY) scripts/evaluate_precision.py

eval-levels:      ## FR1: the 48-item labelled level set through the real classifier and policy (~30 s)
	$(PY) scripts/evaluate_levels.py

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

report:           ## build the report .docx (+ .pdf with LibreOffice): report, matrix and AI-usage appendices; needs pandoc
	scripts/build_report.sh

submission:       ## the submission folder: all documents as PDF, diagrams, source zip of HEAD (needs pandoc, soffice)
	scripts/build_submission.sh

clean:
	rm -rf .pytest_cache var/*.db results/pilot
