PY ?= .venv/bin/python

.PHONY: kill-switch-reset demo-failures clean-room setup models hermes-install skills webui-install webui-setup demo-files up up-offline adversarial down device-model test test-live lint format coverage check run portal smoke stress e2e-artifacts scenarios evidence eval eval-quick eval-attachments eval-levels eval-precision policy-sign policy-verify obs-up obs-down obs-check obs-verify isolation-check eval-frozen-levels eval-frozen-spans eval-frozen frozen-set load docker hermes-demo hermes-chat hermes-ui diagrams submission clean release-key release verify-release deploy backup restore-drill crash-drill typecheck sast audit-deps sbom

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
	$(PY) -m ruff check secure_hermes tests scripts demo
	$(PY) -m ruff format --check secure_hermes tests scripts demo
	$(dir $(PY))actionlint .github/workflows/*.yml

format:           ## apply ruff's formatter
	$(PY) -m ruff format secure_hermes tests scripts demo

typecheck:        ## mypy on the whole package, no module exempt (settings in pyproject.toml)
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

demo-failures:    ## for the demo: malformed requests get typed 4xx; one user over 120 calls a minute gets 429 with Retry-After (about 125 short real calls)
	$(PY) scripts/demo_failures.py

kill-switch-reset: ## operator reset of a tripped kill switch on the running gateway (SH_ADMIN_KEYS in .env); it stays tripped across restarts until this
	@$(PY) -c "import httpx; from dotenv import dotenv_values as v; k = (v('.env').get('SH_ADMIN_KEYS') or '').split(',')[0].strip(); assert k, 'SH_ADMIN_KEYS is not set in .env'; r = httpx.post('http://127.0.0.1:8787/admin/kill-switch/reset', headers={'Authorization': 'Bearer ' + k}); print(r.status_code, r.text)"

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

evidence:         ## every evaluation of docs/EVALUATION.md §0 in sequence (needs `make up`; about 1 h 5 min)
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

obs-up:           ## observability (ADR-38): collector, Prometheus + §K alerts, Alertmanager, Grafana, Tempo, Loki
	scripts/obs_up.sh

obs-down:         ## stop the observability stack (its data volumes are kept)
	docker compose -f docker-compose.observability.yml down

obs-check:        ## validate the Prometheus config and alert rules with promtool (needs the pulled image)
	docker run --rm --entrypoint promtool -v "$(CURDIR)/deploy/observability:/cfg:ro" \
	  prom/prometheus:v3.5.0@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996 \
	  check rules /cfg/alerts.yml

policy-sign:      ## two-person rule (ADR-37): sign config/policy.json as SIGNER with the SSH key KEY
	@test -n "$(SIGNER)" -a -n "$(KEY)" || { echo "usage: make policy-sign SIGNER=<owner> KEY=<ssh private key>"; exit 2; }
	mkdir -p config/policy.sigs
	ssh-keygen -Y sign -f "$(KEY)" -n secure-hermes-policy < config/policy.json > config/policy.sigs/$(SIGNER).sig
	@echo "signed config/policy.json as $(SIGNER)"

policy-verify:    ## who signed config/policy.json (needs SH_POLICY_SIGNERS, an allowed-signers file)
	$(PY) scripts/policy_verify.py

frozen-set:       ## check that eval/frozen/frozen-1000.jsonl (1,000 held-out requests) matches its generator and manifest
	$(PY) eval/frozen/make_frozen.py --check

eval-frozen-levels: ## FR1 on the frozen set: the real classifier and policy; nothing to the cloud; resumable (ARGS="--out DIR")
	$(PY) scripts/evaluate_frozen.py levels --concurrency 4 $(ARGS)

eval-frozen-spans: ## G3 on the frozen set: masked gold spans per language and type, over-masking; nothing to the cloud; resumable
	$(PY) scripts/evaluate_frozen.py spans --concurrency 4 $(ARGS)

eval-frozen:      ## G2, G4, G5, NFR1, NFR2 on the frozen set: masked arm + unmasked baseline through the real gateway; resumable
	$(PY) scripts/evaluate_frozen.py e2e --concurrency 4 $(ARGS)

load:             ## NFR4 load test: 20 sessions, 1 req/s, 30 minutes (needs a running gateway)
	$(PY) scripts/loadtest.py --sessions 20 --rate 1 --minutes 30 --pid $$(lsof -ti tcp:8787 -sTCP:LISTEN)

obs-verify:       ## ADR-38 live: targets up, rules loaded, traces and logs stored, no request value in them (after obs-up + traffic)
	$(PY) scripts/obs_verify.py $(ARGS)

isolation-check:  ## ADR-39 live: docker-compose.yml's networks, the real egress proxy, a probe in the gateway's seat; ARGS=--real for the built gateway image
	scripts/check_isolation.sh $(ARGS)

docker:           ## build and start the containerised gateway
	docker compose up --build -d

hermes-demo:      ## ask the real Hermes Agent one question through the gateway (needs a running gateway)
	scripts/hermes_demo.sh

hermes-chat:      ## interactive Hermes Agent chat in the terminal through the gateway (needs a running gateway)
	scripts/hermes_chat.sh

hermes-ui:        ## Hermes Agent's own web dashboard + chat on :9119, pinned to the gateway (alternative UI)
	scripts/hermes_ui.sh

release-key:      ## make the Ed25519 operator key that signs releases (var/keys, mode 0600; never committed)
	$(PY) scripts/release.py key

release:          ## sign a release manifest of this clean checkout: var/releases/<id>/manifest.json (§J)
	$(PY) scripts/release.py create

verify-release:   ## check a release's signature, id, files, model files and snapshots: make verify-release RELEASE=<id>
	$(PY) scripts/release.py verify $(RELEASE)

deploy:           ## roll back or forward: verify RELEASE=<id>, check it out in var/releases/<id>/tree; restart only with APPLY=1
	$(PY) scripts/release.py deploy $(RELEASE) $(if $(APPLY),--apply,)

# The database scripts/up.sh gives the gateway (its SH_DB_PATH).
BACKUP_DB ?= var/dev.db
backup:           ## encrypted backup of the gateway's content-free database into var/backups (newest 14 kept; §K)
	$(PY) scripts/backup.py backup --db "$(BACKUP_DB)"

restore-drill:    ## restore the newest backup into a temp folder, check integrity, counts and the audit chain; log in results/
	$(PY) scripts/backup.py drill

crash-drill:      ## kill a throwaway gateway (own port, temp state) mid-stream with SIGKILL, restart it, check the turn ends CRASHED and the audit chain verifies; result in results/
	$(PY) scripts/crash_recovery.py

diagrams:         ## the one-page architecture figure (SVG, then PNG with rsvg-convert) and the Mermaid diagrams (mermaid-cli; MMDC_ARGS="-p puppeteer.json" to name a browser)
	$(PY) docs/diagrams/architecture.py
	rsvg-convert -z 2 docs/diagrams/architecture.svg -o docs/diagrams/architecture.png
	for n in components state-machine sequence; do \
	  mmdc -q $(MMDC_ARGS) -i docs/diagrams/$$n.mmd -o docs/diagrams/$$n.svg -b white; \
	  mmdc -q $(MMDC_ARGS) -i docs/diagrams/$$n.mmd -o docs/diagrams/$$n.png -b white -s 2; \
	done

submission:       ## the submission folder: all documents as PDF, diagrams, source zip of HEAD (needs pandoc, soffice)
	scripts/build_submission.sh

clean:
	rm -rf .pytest_cache var/*.db results/pilot
