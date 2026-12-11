# Secure Hermes: mask locally, reason globally

A privacy gateway between **Hermes Agent** and the cloud LLMs it calls. Hermes talks to the
gateway as if it were OpenAI. Each turn, the gateway:

1. reads any attached file locally into text;
2. decides the classification level (Open / Confidential / Sensitive / Secret);
3. finds sensitive spans (names, organisations, Emirates IDs, IBANs, amounts, dates…) in English and Arabic;
4. replaces each one with a typed session token (`[PERSON_1]`, `[AMOUNT_2] (higher amount)`);
5. sends only that masked text to the cloud model;
6. restores the original values in the answer, by code, from an encrypted session vault.

Secret turns are not masked and sent to the cloud lane: the local lane's answer model answers
them. A Sovereign turn, and a turn where a detector or check fails or is unsure, is answered by
the model on this machine, or refused with an explicit error; it is never sent on unmasked. Hermes writes output files with its own
file tools, and the files hold the real values; the cloud model only ever wrote tokens.

This repository implements the architecture document *Mask Locally, Reason Globally: Secure
Hermes Production Architecture* (25 Oct 2026). It is the Final Implementation and Deployment
Deliverable; [docs/SUBMISSION.md](docs/SUBMISSION.md) maps every item of the brief to its file.

> **Use synthetic data only.** Two managed services in the UAE stand in for parts of the
> architecture, and both can receive plaintext in the shipped configuration:
>
> | Model | Receives | For which turns |
> |---|---|---|
> | Core42 `gpt-4o` (local lane) | **plaintext** | classification and residual spans of every turn that is not Sovereign on the device; images and scans |
> | Azure AI Foundry `gpt-6.1-sol`, fallback `gpt-5.6-sol` (cloud lane) | **masked text only** | Confidential and Sensitive turns; Open turns as written (only the agent's system prompt is masked) |
> | Azure AI Foundry `gpt-5.6-sol` (local answers) | **plaintext** | Secret turns only: a turn the classifier or a document label rated Secret (ADR-40) |
> | Qwen3.5-9B on this machine (llama.cpp) | plaintext that never leaves the machine | Sovereign turns, every turn that fails closed or was raised to Secret out of doubt, every local turn while a kill switch is off, and any local answer `gpt-5.6-sol` does not give (ADR-33, ADR-41) |
>
> `SH_LOCAL_LANE=device` moves the whole local lane onto this machine, so that providers receive
> masked text only (ADR-36): that is the proposal's design, and it is slower on a laptop
> ([EVALUATION §7d](docs/EVALUATION.md)). See [ADR-6, ADR-7, ADR-40 and ADR-41](docs/DECISIONS.md).

| Document | Contents |
|---|---|
| [docs/SUBMISSION.md](docs/SUBMISSION.md) | **Start here when grading:** every item and requirement of the final brief mapped to its file |
| [docs/diagrams/architecture.png](docs/diagrams/architecture.png) | **The final architecture diagram** of the deployed system: components, interfaces, data flows and where each runs |
| [docs/IMPLEMENTATION_REPORT.md](docs/IMPLEMENTATION_REPORT.md) | The Initial Implementation's report (12 Nov 2026), kept for the history. The final report is a separate document written by the author (see SUBMISSION.md) |
| [docs/TRACEABILITY.md](docs/TRACEABILITY.md) | **Proposal-to-implementation matrix**: every requirement, component, interface and commitment, with its status (Completed / Partial / Modified / Simulated / Not implemented) and evidence |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Every implementation decision (ADR-6 to ADR-41): what changed, why, what it costs |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | The architecture as built: the deployed system, trust boundary, state machine, sequence, capacity, code map |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Tests and measured privacy, utility, level accuracy, latency, load, cost; every run with its file |
| [docs/AI_USAGE.md](docs/AI_USAGE.md) | Contribution and AI-usage declaration |
| [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) | Shot list for the recorded demo (about 10 minutes), every command checked on the final build |
| [experiments/](experiments/README.md) | The §L validation experiments (EXP-1, EXP-2) and the synthetic dataset generator |

## Results at a glance

Final build, 11 December 2026: real models end to end, synthetic bilingual data, one laptop.
[EVALUATION.md §0](docs/EVALUATION.md) has every target of the proposal with its status and the
reason; `make evidence` reruns the batteries.

| Target of the proposal | Result | Status |
|---|---|---|
| Classifier recall on Confidential+ ≥ 99% (FR1) | **752 / 752** on the frozen set of 1,000 held-out requests (95% lower bound 99.6%) | Met |
| Span recall ≥ 99% per language (FR2, text) | 100% on the three templated sets; on the frozen set, held out, **English 99.7%, Arabic 98.3%** (99.7% after a fix the run led to, post hoc) | Met in English, not in Arabic |
| No disclosure in 1,000 held-out requests (NFR1) | **31 of 3,613 values left whole** on the frozen set: 25 Arabic names written after an attached "and" (fixed after the run; 9 values still leave on those requests, post hoc) and 6 place names in one template (open) | **Not met** |
| Sensitive values in cloud payloads, other sets | **0 / 2,520** on three text sets, **0 / 2,736** across 288 attachments, 0 in every agent, file, scenario and adversarial run | |
| Exact restoration 100%, none across sessions (FR3) | **972 / 972** tokens on the templated sets, 1,731 / 1,731 on the frozen set; another session or user gets `[withheld]` | Met |
| Fail closed on any failed safeguard (FR4) | a failed turn is answered on this machine or refused; provider outages 4 / 4 | Met |
| Utility ≥ 90% of the unmasked baseline (NFR2) | frozen set: answers correct **97.2% masked against 95.7% unmasked** (ratio 1.016), LLM judges 0.98; 288 / 288 on the templated sets | Met (automatic score and LLM judges; no human reviewers) |
| p95 ≤ 20 s end to end; first token ≤ 5 s; local stages ≤ 6 s (NFR3) | **4.2 s**; 3.1 s; 1.3 s on the frozen set (templated sets: 4.5 s; 2.5 s; 1.3 s) | Met on this host |
| 20 sessions, ≥ 1 request/s for 30 min, < 1% errors (NFR4) | **1,817 / 1,817**, 0 errors, 1.0 req/s (60 started and 58–61 completed a minute), p95 4.7 s | Met |
| Cost < US$0.08 per request (NFR6) | **US$0.0006** per cloud request | Met for the metered cloud lane |
| Build gate: tests, static analysis, CVE scan (G1) | 892 offline tests, mypy, ruff, Semgrep, gitleaks, CVE scan, SBOM on every push; green on the final code (GitHub Actions run 48688276805); releases signed, the image not | Met, except image signatures |
| False positives ≤ 10% of masked values (G3) | 2.8% on the templated set; 25.4% on the frozen set (15.4% on Confidential+ requests) | Met on one, not on the other |
| Image pixel redaction (FR2); availability in a pilot (NFR5); task-time study (NFR8); canary (G8) | not built (pixel redaction, canary) or not measurable without a pilot (NFR5, NFR8) | Not implemented; not measurable here |

Also on the final build: agent stress test **12 / 12** and **36 / 36** with 0 leaks; files in
(22 formats) and out (Word, PDF, Excel, PowerPoint, HTML) **30 / 31** and **29 / 30** with 0 leaks
(the miss: the provider's filter refuses the prompt-injection document); adversarial battery
**73 / 73**; multi-user scenarios **37 / 37**;
monitoring chain 14 / 14; container network rule 28 / 28; backup restored and audit chain valid;
three signed releases deployed in turn with a rollback in 52 s (`results/release-2026-12-11.log`).

The tables below are the history: the same measures on each earlier build.

Initial Implementation build, 12 November 2026
([EVALUATION.md §0](docs/EVALUATION.md)):

| Measure | Result | Target |
|---|---|---|
| Sensitive values that left the network | **0** in every run: 0 / 840 on the 96-item set, 0 / 840 on each of two held-out sets, **0 / 2,736** across 288 attachments, 0 in every end-to-end and adversarial turn; no partial leak (a surname, an ID's digits) either | 0 |
| Span precision (masked values that are real sensitive spans) | **96.2%** (3.8% over-masked) | false positives ≤ 10% |
| Tokens restored exactly | **100%** (956 / 956 over three sets) | 100% |
| Answer accuracy vs. the unmasked baseline | **100% vs 100%** (utility ratio 1.00) | ≥ 90% |
| Level decision, 48 labelled requests | exact level 45 / 48; recall on Confidential+ **36 / 36**; Secret classified Secret and kept local **12 / 12** | ≥ 99% recall (36 items cannot show 99%) |
| End-to-end latency p95, single turn | **3.9 s** | ≤ 20 s |
| Sustained load: 20 sessions for 30 min | **1,818 / 1,818** requests completed, **0 errors**, 1.0 req/s (58–62 per full minute), p95 **5.1 s** | ≥ 1 req/s, p95 ≤ 20 s |
| Portal → Hermes agent → gateway (stress test) | **12 / 12** sequential; **35 / 36** and **36 / 36** at concurrency 4 × 3 rounds; **0 leaks** | |
| Files in (22 formats) and out (agent-written files) | **21 / 22** sequential, **19 / 21** and **20 / 21** at concurrency 3; **0 leaks**; the misses are a provider refusal of the prompt-injection document and one turn that failed closed during a Core42 outage | |
| Adversarial test (evasive layouts, injection, isolation, malformed input and files, concurrency, outages) | **64 / 64** (50 / 58 before the fixes it led to, ADR-31) | |
| Cloud cost per request | **US$0.0007** | < US$0.08 |
| Automated tests | **327 offline + 3 live**, all passing; coverage 89%; lint clean (docstrings, complexity); clean-room install passes | |

Multi-user build, 7 December 2026 (Open WebUI, per-user isolation, on-device Sovereign lane,
admission control; ADR-32 to ADR-34), on the same laptop and models
([EVALUATION.md §0](docs/EVALUATION.md)):

| Measure | Result |
|---|---|
| Multi-user scenario test: hidden content in files, multi-turn, encodings, agent folders, cross-user access, outages, the Open WebUI pipe | **36 / 36** scored scenarios, **0 leaks** (on the last two runs; the first runs found the four defects fixed in ADR-32) |
| Sovereign turn through Open WebUI | answered by Qwen3.5-9B **on this device**, no external call |
| Portal → Hermes agent → gateway (stress test) | **12 / 12** sequential, **36 / 36** at concurrency 4 × 3 rounds, **0 leaks**; p95 7.3 s and 13.3 s |
| Adversarial test (evasion, injection, isolation, malformed input, 40 sessions at once, outages) | **64 / 64** |
| Files in (22 formats) and out, through the agent | **21 / 22** sequential, **20 / 21** at concurrency 3, **0 leaks** (the miss: Foundry's filter refused the prompt-injection document) |
| Automated tests | **449 offline + 3 live**; lint clean |

Files and attachments build, 7–8 December 2026 (Word, PDF, Excel, PowerPoint and HTML made by the
agent, Anthropic's skills; ADR-35), on the same laptop ([EVALUATION.md §0](docs/EVALUATION.md)):

| Measure | Result |
|---|---|
| Multi-user scenario test, now with an attachment sent through Open WebUI's pipe | **37 / 37**, **0 leaks** |
| Files in and out, with all five office formats and an Arabic workbook made by the agent | **30 / 31** sequential, **29 / 30** at concurrency 3, **0 leaks**, 27 made files opened and checked each run (the miss: Foundry's filter refused the prompt-injection document) |
| Adversarial test; stress test | **64 / 64**; **12 / 12** sequential and **36 / 36** at concurrency 4, **0 leaks** |
| Open WebUI in the browser | a Word memo attached, a deck, a PDF and an Arabic workbook with computed `SUM` made from it; another user gets 404 on those files |
| Automated tests | **719 offline** (570 tests and a check of every result file for keys and local paths); lint clean |

Proposal-alignment build, 8–9 December 2026 (the on-device local lane, strict profile and signed
policy, tracing and the observability stack, the egress proxy; ADR-36 to ADR-39; plus the
sandboxed document parser, review of answers, crash recovery, releases, backups, the frozen
1,000-request set and the CI gate). Measured results are in [EVALUATION.md](docs/EVALUATION.md):

| Measure | Result |
|---|---|
| Automated tests | **935 offline** passed (3 live tests deselected); ruff clean; mypy clean on 59 files (four modules were exempt on that build; none is on the final build) |
| Frozen set, levels (FR1), device classifier | **Confidential+ recall 752 / 752** (one-sided 95% lower bound 99.6%); exact level 74.5%; 21 of 145 Secret rated lower and sent masked; 132 of 248 Open over-raised |
| Frozen set, spans (FR2 text) | 96.9% of gold values in cloud-lane items masked (English 97.8%, Arabic 95.9%); 100% for every type with a rule; identifiers 71.8%, since fixed by a rule (not yet measured held-out) |
| Frozen set, end to end (NFR1, NFR2), held out | utility: answers correct 96.9% masked vs 96.2% unmasked (ratio 1.007); privacy: **73 of 3,007 gold values leaked** (68 identifiers; 86 by the checker as corrected on 11 December), **5 after the identifier rule** (post hoc; 17 by the corrected checker) |
| On-device classifier latency | p50 2.4 s, p95 8.0 s per request on the laptop; 10% of requests ran past the 8 s budget and failed closed |
| CI gate on GitHub | passed (lint, mypy, tests, Semgrep, gitleaks, CVE scan, SBOM) |
| Restore drill of an encrypted backup | passed, audit chain valid (`results/restore-drill-2026-12-08.log`) |
| Observability stack, live | **14 / 14** (`make obs-verify`): targets up, 18 rules loaded, turns as traces, gateway and portal logs in Loki, no request value stored; 4 faults found and fixed |
| Container network rule, live | **28 / 28** with the real gateway image (`make isolation-check ARGS=--real`): no route out but the egress proxy; only the two provider hosts and the device model reachable; real turns answered through it. The image's model files match Hugging Face's hashes (11 / 11) |
| Images read on the device | 96 images and scans: 0 leaked, answers 100% correct; text recall 99.6–100% English, 78–81% Arabic (Core42 75–87%); 25–40 s a file |

## Requirements

| Need | For | Install |
|---|---|---|
| macOS or Linux, Python 3.12, [uv](https://docs.astral.sh/uv/) | everything | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| A **Core42** API key with a `gpt-4o` deployment | the local lane (classifier, residual spans, vision); not needed in offline mode | — |
| An **Azure AI Foundry** resource with `gpt-6.1-sol` and `gpt-5.6-sol` deployments | the cloud lane, and `gpt-5.6-sol` also writes local-only answers (ADR-40; `config/models.json` `local.answer_provider`); not needed in offline mode | — |
| About 2 GB of disk | GLiNER (`urchade/gliner_multi_pii-v1`) and Whisper `small`, on CPU | downloaded once (below) |
| **Hermes Agent v0.14.0** at the pinned commit, and git | `make up`, `make hermes-chat`, `make hermes-ui` | `make hermes-install` |
| LibreOffice, ffmpeg, Tesseract with Arabic | legacy Office/OpenDocument/RTF, audio/video, OCR fallback; PDFs and computed formulas in files the agent makes | macOS: `brew install --cask libreoffice && brew install ffmpeg tesseract tesseract-lang`; Ubuntu: `sudo apt install libreoffice-core ffmpeg tesseract-ocr tesseract-ocr-ara` |
| Open WebUI 0.13.5 (optional) | the multi-user interface on :8090 | `make webui-install` (its own environment, `.venv-webui`) |
| llama.cpp and `models/Qwen3.5-9B-Q4_K_M.gguf` (5.7 GB), about 8 GB of free memory (optional, recommended) | strict Sovereign turns on this machine (ADR-33); turns that fail closed and local answers the answer model does not give (ADR-41), which are refused with 503 without it; with `SH_LOCAL_LANE=device`, the whole local lane (ADR-36) | macOS: `brew install llama.cpp`, then `hf download unsloth/Qwen3.5-9B-GGUF Qwen3.5-9B-Q4_K_M.gguf --local-dir models` (add `Qwen3.5-9B-mmproj-F16.gguf`, 918 MB, for images on the device) |
| ClamAV's `clamd` (optional) | a malware scan of every upload before it is parsed (`SH_CLAMD_URL`) | macOS: `brew install clamav`; Ubuntu: `sudo apt install clamav-daemon` |
| Docker (optional) | the gateway container behind the egress proxy; the observability stack | — |

No GPU is needed (the optional on-device model uses Apple silicon's GPU through Metal). Without the two API keys the gateway refuses to start, unless it runs in
**offline mode** with simulated models (below); the offline tests need no keys either.

What a first run costs, measured on the build machine (MacBook Pro, Apple M4 Max, 36 GB, macOS;
the only platform the whole stack was run on, while CI runs the tests on Ubuntu):

| Step | Time | Disk |
|---|---|---|
| `make setup` | about 1 min | `.venv` 1.4 GB |
| `make models` | 2–5 min (download) | about 2 GB in the Hugging Face cache |
| `make hermes-install` | about 2 min | Hermes Agent under `~/.hermes` |
| `make webui-install` (optional) | about 3 min | `.venv-webui` 1.9 GB |
| On-device model (optional) | download of 5.7 GB (+ 0.9 GB) | `models/` 6.1 GB |
| `make check` | about 1 min 45 s (892 tests and a check of every result file, in about 1 min) | — |
| `make up` | about 1 min | state under `var/` |

The deployments the code expects are named in `config/models.json`: `gpt-4o` on Core42 (classify,
vision), `gpt-6.1-sol` and `gpt-5.6-sol` on the Foundry resource. Change the names there if yours
differ.

## Quick start without provider keys (offline mode)

To see the whole system run on a machine without Core42 or Azure keys:

```bash
make setup            # .venv with pinned dependencies; .env with random local keys
make models           # GLiNER and Whisper, once (about 2 GB)
make hermes-install   # Hermes Agent v0.14.0 at its pinned commit
make webui-install    # Open WebUI 0.13.5, the multi-user interface, in its own environment (optional)
make up-offline       # gateway, Hermes, portal and Open WebUI with SIMULATED models; open http://127.0.0.1:8090
```

In offline mode (`SH_OFFLINE=1`, ADR-30) the two model services are **simulated**
(`secure_hermes/offline.py`): the classifier says Confidential when the deterministic detectors
found something and Open otherwise, and the "cloud model" answers by listing the placeholders it
received. Everything else is the real system: rules, dictionaries, GLiNER, levels and policy,
masking, the vault, the egress guard, restoration, the privacy receipts, the audit chain, Hermes
and the portal. The portal's status line, `/readyz` and every answer say the models are simulated.
Real answers, and every number in EVALUATION.md, need the keys below.

## Install and configure

```bash
make setup
```

This creates `.venv`, installs the pinned `requirements.lock` (CPU PyTorch), creates `.env`
from `.env.example` and fills the local keys with random values: `SH_GATEWAY_KEYS`,
`SH_HERMES_API_KEY`, `SH_ADMIN_KEYS`, and for Open WebUI `SH_PORTAL_SERVICE_KEY`,
`WEBUI_SECRET_KEY` and the admin's `SH_WEBUI_ADMIN_PASSWORD` (`scripts/init_env.py`; a value
already set is kept). Without uv: `python3.12 -m venv .venv && .venv/bin/pip install -r
requirements.lock --extra-index-url https://download.pytorch.org/whl/cpu && .venv/bin/pip install
-e . --no-deps && .venv/bin/python scripts/init_env.py`.

```bash
make hermes-install
```

This installs Hermes Agent at the pinned commit (v0.14.0) from its own hash-verified lock file,
into `~/.hermes/hermes-agent`, and adds a `hermes` launcher in `~/.local/bin`.

```bash
make webui-install
```

This installs Open WebUI 0.13.5 into its own environment, `.venv-webui` (about 1.9 GB; it is
kept apart from the gateway's pinned dependencies). Without it, `make up` serves only the
classic single-user page.

```bash
make skills
```

This installs the agent's skills into `var/skills`: docx, pdf, pptx, xlsx, theme-factory,
frontend-design, doc-coauthoring and internal-comms from
[anthropics/skills](https://github.com/anthropics/skills) at a pinned commit (Apache-2.0 at that
commit; `var/skills/THIRD_PARTY_NOTICES.md`), and Secure Hermes's own `secure-files` skill. `make up`
runs it once if `var/skills` is missing. LibreOffice (`brew install --cask libreoffice`) is needed
for Arabic PDFs and for spreadsheets whose formulas are computed when the file is made; without
it, PDFs are simpler and Excel computes the formulas on opening.

Fetch the NER and speech models once (the gateway then runs with `HF_HUB_OFFLINE=1`):

```bash
make models
```

Edit `.env` (only the first two rows need your values; the other five are already random after `make setup`):

| Variable | Value |
|---|---|
| `CORE42_API_KEY` (and `CORE42_ENDPOINT` if different) | Core42 key |
| `AZURE_FOUNDRY_ENDPOINT`, `AZURE_FOUNDRY_API_KEY` | Foundry resource |
| `SH_GATEWAY_KEYS` | One or more random runtime keys; Hermes and the portal use the first |
| `SH_HERMES_API_KEY` | Random key the portal uses to call Hermes's API server |
| `SH_ADMIN_KEYS` | Random operator key for resetting a tripped kill switch and exporting the audit chain; must differ from the runtime keys |
| `SH_PORTAL_SERVICE_KEY` | Random key Open WebUI's Secure Hermes function uses to call the portal on behalf of its signed-in users |
| `WEBUI_SECRET_KEY`, `SH_WEBUI_ADMIN_EMAIL`, `SH_WEBUI_ADMIN_PASSWORD` | Open WebUI's session secret and its first admin (created on first start) |

To generate a random key yourself:

```bash
python3 -c "import secrets; print('sh-' + secrets.token_urlsafe(24))"
```

Optional settings, in the environment or `.env` (the defaults suit `make up`):

| Variable | Default | Effect |
|---|---|---|
| `SH_LOCAL_LANE` | `core42` | Which model classifies, finds residual spans and reads images: `core42` (ADR-40; local-only answers then come from `config/models.json` `local.answer`, Foundry's `gpt-5.6-sol`), `device` (the on-device model does all of it, ADR-36; refuses to start without a device URL) or `auto` (device when `SH_DEVICE_MODEL_URL` is set, else Core42) |
| `SH_DEVICE_MODEL_URL` | unset; `make up` sets `http://127.0.0.1:8089/v1` when it starts the device model | The on-device model (any OpenAI-compatible server on this machine). It answers Sovereign turns, turns that fail closed and local answers the answer model does not give. `SH_NO_DEVICE=1 make up` runs without it |
| `SH_DEVICE_ASSESS_TIMEOUT_S` | `20` | Seconds for one classification on the device model |
| `SH_DEVICE_PARALLEL` | `3` | Requests llama-server serves at once (`scripts/device_model.sh`); answers may hold all but one, so classification never waits |
| `SH_DEVICE_VISION` | off | `1`: the device model reads images too (Sovereign turns' included). Needs llama-server started with a vision projector; `make up` sets it when the running server reports one |
| `SH_DEVICE_MMPROJ` | `models/Qwen3.5-9B-mmproj-F16.gguf` | The vision projector `scripts/device_model.sh` loads (`--mmproj`) when the file is present |
| `SH_PORTAL_HOSTS` | unset | Extra `Host` names the classic page and service API answer to; requests for any name but `127.0.0.1`, `localhost` and `[::1]` are refused with 421 (ADR-41) |
| `SH_GRAFANA_PORT` | 3000 | Grafana's loopback port for `make obs-up`; it refuses to start on a taken 3000 |
| `SH_POLICY_SIGNERS`, `SH_POLICY_MIN_SIGNERS` | unset, `2` | Two-person rule (ADR-37): an OpenSSH allowed-signers file naming the data owners (a relative path is read from `config/`); `policy.json` is then used only with at least that many valid signatures (2 or more) in `config/policy.sigs/` |
| `SH_OTEL_ENDPOINT` | unset | OTLP/HTTP base URL of an OpenTelemetry Collector (`http://127.0.0.1:4318`); one content-free trace per turn, and the process's log records (ADR-38). `OTEL_EXPORTER_OTLP_ENDPOINT` also works; `make up` sets it for the gateway and the portal when a collector answers on :4318 |
| `SH_PROXY_ALLOW`, `SH_PROXY_ALLOW_HTTP` | unset; in Compose the host's llama-server | Egress proxy only (ADR-39): extra `host[:port]` names it may `CONNECT` to besides the Core42 and Foundry hosts, and the hosts it may reach over plain HTTP |
| `SH_DOC_ISOLATION` | on | `off` parses attachments in the gateway process instead of a sandboxed worker (`/readyz` shows `documents.isolation`) |
| `SH_DOC_PARSE_TIMEOUT_S` | `120` | Seconds one document may take in the worker; then the file is blocked |
| `SH_CLAMD_URL` | unset (no scan) | `unix:///path/clamd.sock` or `tcp://host:3310`: every upload is scanned first; a detection is 403 `SH_DOC_MALWARE`, a scanner that cannot scan is 503 `SH_DOC_SCANNER_UNAVAILABLE`. clamd's default `StreamMaxLength` (25 MB) is below the 50 MB upload limit: raise it |
| `SH_DOC_JOBS_DB` | `documents.db` next to the audit DB | The asynchronous upload queue (`POST /v1/documents?mode=async`) |
| `SH_RELEASE_ID` | `dev` | A signed release id (`make release`); the gateway does not start if it fails to verify |
| `SH_HERMES_STATE_DB`, `SH_HERMES_HISTORY_TTL_S` | `var/hermes-api-home/state.db`, 30 days | Hermes sessions with no message for this long are purged; `off` disables |
| `SH_WEBUI_DB`, `SH_WEBUI_CHAT_TTL_S` | `var/webui/webui.db`, 30 days | Open WebUI chats not updated for this long are purged; `off` disables |
| `SH_BACKUP_EVERY_S` | 86400 | The gateway makes an encrypted backup of its database in `backups/` next to it (key in `keys/`) when the newest is older than this; `0` disables |

Behaviour that reviewers should be able to read lives in versioned files:

| File | Contents |
|---|---|
| `config/policy.json` | Level routing, rule floors, label markings, tools allowed per level (write tools up to Sensitive), workspace tools, limits, confidence threshold, Secret task types and residual-risk limit, and the `egress_enabled` kill switch (hot-reloaded) |
| `config/policy.sigs/<owner>.sig` | The data owners' signatures over `policy.json`, when the two-person rule is on (`make policy-sign`) |
| `config/quasi_identifiers.json` | Districts masked on Sensitive and Secret turns (the strict profile, ADR-37) |
| `config/models.json` | Local and cloud model routes, reasoning effort, prices |
| `config/dictionaries/*.json`, `config/allowlist.json` | Terms always masked (codenames); public names never masked by NER |
| `deploy/hermes/config.yaml` | Hermes pinned to the gateway: main model, all auxiliary tasks, toolsets, the file reader |
| `deploy/webui/open-webui.env` | Open WebUI's settings: every model, search, code, web-fetch, memory and tool-server route off, so the Secure Hermes function is its only way to a model; no self sign-up; admins cannot read users' chats |
| `deploy/observability/` | Collector, Prometheus, §K alert rules, Alertmanager, Grafana dashboard, Tempo and Loki settings (ADR-38) |
| `secure_hermes/webui/*.py` | The three Open WebUI functions (the Secure Hermes models, the Sovereign toggle and the review action), installed from here at every start |

## Run it

### In the browser (recommended)

```bash
make up
```

This starts up to five processes and prints when each is ready (about a minute; GLiNER and Open
WebUI's first start take most of it):

| Process | Port | Role |
|---|---|---|
| Gateway | :8787 | The privacy gateway |
| Hermes Agent API server | :8642 | Isolated `HERMES_HOME` under `var/`; your `~/.hermes` is untouched |
| Portal | :8080 | The classic single-user page, and the API Open WebUI calls (with the service key) |
| Open WebUI | :8090 | The multi-user interface (ADR-32); its data in `var/webui`. Skipped if not installed, or with `SH_NO_WEBUI=1` |
| On-device model (llama-server) | :8089 | Qwen3.5-9B for Sovereign turns (ADR-33) and turns that fail closed (ADR-41). Started when llama.cpp and the model file are present; `SH_NO_DEVICE=1` skips it |

#### Open WebUI (multi-user)

Open **http://127.0.0.1:8090** and sign in with `SH_WEBUI_ADMIN_EMAIL` and
`SH_WEBUI_ADMIN_PASSWORD` from `.env`. Add people under **Admin Panel → Users**; there is no self
sign-up. Each person gets their own chats and their own folder for the agent's files, and cannot
see anyone else's chats, files or privacy receipts; the admin cannot open users' chats either.

| Feature | How it works |
|---|---|
| **Secure Hermes · Agent / · Chat** | The only two models. Agent uses Hermes's tools in the user's own folder; Chat answers directly. Both go Open WebUI → portal → Hermes → gateway, masked |
| **Status line** | Under each answer: level, how many values were masked, the lane (cloud model, local lane, this device), cost, time |
| **Privacy receipt** | A card under each answer: level and why, what was masked by type, the lane, model calls, tokens and cost. "What the cloud model saw" opens exactly the masked text that left |
| **Thinking** | The model's reasoning, restored on this machine, in Open WebUI's thinking panel; each tool step shows as a status |
| **Attachments** | Files are parsed and masked on this machine by the gateway's document service (every type in the table below), not by Open WebUI. Images and scans are read by the local lane's vision model: Core42 by default; on this machine only (the on-device model, or local OCR) when the file is attached while the Sovereign switch is on |
| **Files the agent writes** | Attached to the answer for download, and kept in the user's folder (`var/workspace/users/<id>/`) |
| **Sovereign** (shield in the message box) | With the on-device model running (the default with `make up`), nothing in the turn leaves this machine, not even for classification: the status line says "on this device only". Without it the turn is refused with 503 (ADR-41): Sovereign never falls back to a provider |
| **Review** (buttons under each answer) | Each answer is a draft until you approve it ("Approve answer"; if you edited it first, the approval is recorded as an edit), or choose "Ask for a local answer", which asks again with Sovereign on. Verdicts go to the gateway's audit chain as ids and hashes, never text. Switching off the Secure Hermes function's `REQUIRE_REVIEW` valve (on by default) stops the drafts. Approving never lets a Secret turn leave |
| Titles, tags, follow-up suggestions | Made on this machine without any model call, so nothing about a chat leaves for them |

`make up` installs the three functions from `secure_hermes/webui/` and sets up the models every
time it starts (`scripts/webui_setup.py`; `make webui-setup` re-runs it). Edit the functions in
this repository, not in Open WebUI's editor. Open WebUI keeps chat history (restored text) in
`var/webui/webui.db` on this machine; the gateway purges chats not updated for 30 days (files
uploaded to Open WebUI stay in its own file store).

#### Classic page (single user)

Open **http://127.0.0.1:8080**. The interface follows the AIN Agentic Platform's Assistant:

| Feature | How it works |
|---|---|
| **Agent / Chat** | Agent can use Hermes's tools (read files, write output files); Chat answers directly |
| **+ Files & sources** | Click, drag and drop, or paste. Every file is read locally and shows its type, pages and label |
| **Answer chips** | Level, cloud or local lane, how many values were masked, cost, time |
| **Thinking** | The model's reasoning, restored on this machine, and each Hermes tool step (ADR-21) |
| **How was this built?** | For every model call: the level and why, what was masked, and **exactly what the cloud model saw** |
| **Output files** | Ask for a file ("save a brief as brief.md"); Hermes writes it into `var/workspace`, a link appears, and the **Library** lists it |
| **Sovereign** | Answered on the local lane only; nothing goes to the cloud model. With the on-device model running (`make up` starts it when it can), nothing leaves the machine: no provider is called, Qwen3.5-9B on llama.cpp answers, and the receipt names `local:device:qwen3.5-9b` (ADR-33); without it a Sovereign turn is refused with 503 (ADR-41) |
| **Temporary** | The chat is not saved (others are kept in this browser only) |
| **ع / ◐** | Arabic interface (right to left) and light/dark theme |

Try the example cards, or generate synthetic files to upload with `make demo-files` (they land
in `var/demo`). Stop everything with `make down`.

![Portal: restored answer and what the cloud model saw](docs/images/portal-en.jpg)

![Portal: the model's thinking and Hermes's tool steps, above the answer and the file it wrote](docs/images/portal-thinking.jpg)

#### Attachments

| Type | Read with |
|---|---|
| PDF (text and scanned), Word, Excel, PowerPoint | pypdf / python-docx / openpyxl / python-pptx; scans by the local lane's vision model |
| .doc, .xls, .ppt, OpenDocument, RTF | converted locally by LibreOffice |
| E-mail (.eml, Outlook .msg) | headers, body and attachments, recursively |
| HTML, XML, SVG, JSON, CSV, Markdown, code, text, EPUB | text extraction (scripts dropped, entities never expanded) |
| SQLite databases, Parquet | schema and the first rows of each table, read-only |
| ZIP, TAR, gzip | unpacked in memory with zip-bomb, member and depth limits |
| Images and photos | the local lane's vision model (Core42 `gpt-4o` by default; the on-device model for Sovereign turns and with `SH_LOCAL_LANE=device`): exact text, a description, and flags for faces, signatures, stamps and ID documents; Tesseract fallback |
| Audio and video | transcribed offline with ffmpeg + Whisper; video key frames described |
| Executables, RAR/7z, password-protected files | refused with a clear message |

Microsoft Purview sensitivity labels in Office and PDF files, and markings like "CONFIDENTIAL"
in headers, set the level. A signature or stamp in an image raises the level to Confidential, and
an ID document to Sensitive.

#### Files the agent makes

Ask in Agent mode for a Word document, a PDF, an Excel workbook, a PowerPoint deck, a web page,
or CSV, Markdown, JSON or text ("Make a two-page brief as brief.docx and a five-slide deck"). The
agent has no terminal; it calls `make_file`, which renders the file on this machine from content
written with placeholders, after the gateway has put the real values back (ADR-35):

| Format | What you get |
|---|---|
| Word (.docx) | Title, themed headings, tables with a shaded header, Arabic paragraphs right to left |
| PDF | The Word document printed by LibreOffice (Arabic shaped) |
| Excel (.xlsx) | One table per sheet, styled header, number and currency formats, frozen header and filter; formulas (`=SUM`, `=B2-B3`, lookups) computed when the file is made; web, link and external-workbook functions refused |
| PowerPoint (.pptx) | 16:9 deck: title and section slides, bullets, table slides, slide numbers, speaker notes; long slides continue on the next |
| Web page (.html) | One self-contained styled page, no scripts, right to left when Arabic |
| CSV, Markdown, JSON, text | CSV cells that would run as formulas are quoted; UTF-8 with BOM for Excel |

Add a theme by name ("use the ocean-depths theme"): arctic-frost, botanical-garden, desert-rose,
forest-canopy, golden-hour, midnight-galaxy, modern-minimalist, ocean-depths, sunset-boulevard,
tech-innovation. The file appears under the answer (Open WebUI) and in the Library (classic page).

### In the terminal with Hermes

```bash
make run           # the gateway alone on :8787; GET /readyz says when it is ready
```

```bash
make hermes-chat   # in another terminal: Hermes's own chat, pinned to the gateway
```

```bash
make hermes-ui     # or Hermes's web dashboard and chat on http://127.0.0.1:9119
```

Hermes in these forms reads local files of every type through the `secure_docs` MCP tool. By
default it reads only `var/uploads` and `var/workspace`; set `SH_DOC_ROOTS=~/Desktop:~/Documents`
to allow more. `make hermes-demo` asks one question and prints what the gateway recorded, and
`make smoke` sends one English and one Arabic request.

Call the gateway yourself:

```bash
curl -s http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer $(grep ^SH_GATEWAY_KEYS= .env | cut -d= -f2 | cut -d, -f1)" \
  -H "X-SH-Session: demo-1" -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Aisha Al Suwaidi approved AED 58,405,000 for Oryx Gate Facilities on 27 July 2027. Who approved what?"}]}' -i
```

The response headers say which lane answered (`x-sh-lane: cloud|local`) and the level
(`x-sh-level`).

### The on-device local lane and strict Sovereign mode

Needs llama.cpp (`brew install llama.cpp`) and `models/Qwen3.5-9B-Q4_K_M.gguf` (5.7 GB). `make up`
starts it when both are present; on its own, `scripts/device_model.sh` (or `make device-model`)
starts llama-server on 127.0.0.1:8089 with every layer on the GPU, thinking off, 40,960 tokens
per request and three requests at once (`--parallel 3`), and `scripts/device_model.sh stop` stops
it. The gateway uses it when `SH_DEVICE_MODEL_URL=http://127.0.0.1:8089/v1` is set (`make up` sets
it; optionally `SH_DEVICE_MODEL_NAME`, default `qwen3.5-9b`). By default (ADR-40) Core42 stays
the local lane, because the device as the lane was too slow on a laptop (EVALUATION §7d, §7e). The
device answers three kinds of turn: **Sovereign** turns, which are classified by rules,
dictionaries and GLiNER only and answered on this machine; turns that **fail closed** (a
classifier, detector or guard failure, a level raised to Secret out of doubt, either kill switch,
the cloud lane down), which may not reach a provider unmasked; and local answers the answer model does not give (its content filter, an
outage, an invalid answer). `sh_local_to_device_total{why}` counts the last two and
`sh_local_answers_total{provider}` every local answer; `/readyz` shows `"device_model"`.
`SH_LOCAL_LANE=device` makes it the whole local lane (ADR-36): it then classifies every turn,
finds residual spans and answers Secret turns too, so no turn's text goes to a provider. Without
the device model, Secret turns are answered by the local-lane answer model, and Sovereign turns
and turns that fail closed are refused with 503 (see "Failure behaviour"). With `models/Qwen3.5-9B-mmproj-F16.gguf` (918 MB, from
`unsloth/Qwen3.5-9B-GGUF` on Hugging Face) present, `scripts/device_model.sh` loads it and
`make up` sets `SH_DEVICE_VISION=1`: Sovereign turns' images are read on this machine, and every
image when the device is the lane (EVALUATION §7d). A file attached while the Sovereign
switch is on is read on this machine too (the front ends mark the upload). Not covered: Hermes's
auxiliary calls (titles, compression) carry no Sovereign marker, and a file attached before the
switch was turned on has already been read by the local lane's model.

### Failure behaviour

What a turn does when a part is down, in the shipped configuration (Core42 classifies, Foundry
`gpt-5.6-sol` writes local answers). Every row is a test in `tests/` and, for the provider outages,
a live case of `make adversarial`:

| Failure | With the on-device model | Without it |
|---|---|---|
| Core42 unreachable or its answer invalid (the classifier) | `/readyz` 503. The turn fails closed and the device answers it (`local:device:…`) | 503 `SH_LOCAL_ONLY_UNAVAILABLE`; nothing unmasked reaches Foundry |
| GLiNER down, masking over its 8 s budget, the egress guard hits twice or times out | The device answers | 503 `SH_LOCAL_ONLY_UNAVAILABLE` |
| Azure Foundry unreachable before the first token (3 attempts a route, then the second route) | The device answers (`provider_unavailable`) | 503 `SH_LOCAL_ONLY_UNAVAILABLE` |
| Azure Foundry fails after the first token | The stream ends with an error frame (`stream_error` or `network`), then `[DONE]`; nothing is retried, since that could repeat output | the same |
| `gpt-5.6-sol` filters, refuses or fails a Secret turn's local answer | The device answers | 503 `SH_LOCAL_ONLY_UNAVAILABLE` |
| The on-device model down, or not installed, on a Sovereign turn | 503; never a fallback to a provider | 503 |
| The classifier unsure of a lower level, so the turn is raised to Secret | The device answers (`low_confidence`) | 503 `SH_LOCAL_ONLY_UNAVAILABLE` |
| The client disconnects mid-answer | The request ends `FAILED` (`client_disconnected`); what had left is on record; the admission slot is freed | the same |
| Automatic kill switch (two severe guard hits in an hour) | Confidential, Sensitive and Secret turns are answered on the device until the operator resets it (`make kill-switch-reset`); a restart does not reset it; Open turns still use the cloud lane | those turns are refused with 503 |
| Manual kill switch (`egress_enabled: false` in `policy.json`) | Every turn, Open included, is answered on the device until the file says `true` again; the operator reset does not change it | every turn is refused with 503 |
| Request over the admission limits | 429 `SH_BUSY` / `SH_RATE_LIMITED` with `Retry-After` | the same |
| Malformed request or file | 400 / 413 / 415 / 422 with an `SH_` code; never a 500 | the same |
| A bug in the gateway | 500 `SH_INTERNAL` (or an error frame in a stream), the request recorded as `FAILED`, the traceback in the log without content | the same |
| Gateway killed mid-turn | At the next start the request ends `CRASHED`; the client's retry of the same turn re-masks to the same bytes | the same |
| Retention pass or nightly backup fails | Logged and counted (`sh_purge_failures_total`, `sh_backup_failures_total`); the loop goes on | the same |
| `policy.json` saved with a typo, a wrong type (`"egress_enabled": "false"`) or unreadable | The rules in force stay, **egress is switched off** until the file is valid again, and `/readyz` shows `policy_rejected` | the same |

### Monitoring and audit export

`curl http://127.0.0.1:8787/metrics` gives Prometheus metrics (content-free: requests by lane,
level and decision, refusals, admission, guard hits, kill switch, latency, cloud cost; scrape on
loopback). `curl -H "Authorization: Bearer <SH_ADMIN_KEYS>"
"http://127.0.0.1:8787/admin/audit/export?since=0&limit=1000"` gives the audit chain as NDJSON.
`.venv/bin/python scripts/siem_export.py` polls it every 30 s into `var/siem/audit.jsonl` for a log
forwarder (`--once --out -` for one pass to stdout); a `siem_export.chain_broken` line means an
audit row was altered (ADR-34). Since ADR-38 the metrics also cover cloud time to first token,
admission wait, local-stage times and prefix-cache use, answers by lane and withheld, recovered
and resumed requests, and answer reviews.

The observability stack (ADR-38) runs in Docker, every port on loopback:

| Command | What it does |
|---|---|
| `make obs-up` | Starts the OpenTelemetry Collector, Prometheus with one alert rule per §K row, Alertmanager, blackbox probes, Grafana (SLO dashboard, http://127.0.0.1:3000, or `SH_GRAFANA_PORT` when 3000 is taken; its admin password is made once in `var/grafana_admin_password`), Tempo and Loki (`scripts/obs_up.sh`). `make up` then sends one content-free trace per turn, and the gateway's and portal's log records, to the collector |
| `make obs-down` | Stops it; its data volumes are kept |
| `make obs-check` | Checks the alert rules with promtool (needs the pulled Prometheus image) |
| `make obs-verify` | After some traffic: every target up, the rules loaded, turns stored as traces, logs stored, and no request value in either (`scripts/obs_verify.py`) |
| `make isolation-check` | The container network rule, live: `docker-compose.yml`'s networks and the real egress proxy, a probe in the gateway's seat (`scripts/check_isolation.sh`; needs only the Python base image). `ARGS=--real` puts the built gateway image in the seat and sends two real turns through it (needs `docker compose build sh-gateway`) |

Run live on the build laptop on 9 December 2026 and again on the final build on 11 December (EVALUATION §7d, §7f).

### Policy signatures (two-person rule)

With `SH_POLICY_SIGNERS` naming an OpenSSH allowed-signers file of data owners, the gateway uses
`config/policy.json` only when at least two of them signed it (ADR-37). An unsigned change keeps
the last signed version in force, and `/readyz` shows `policy_signed_by` and `policy_rejected`;
switching egress off needs no signature.

```bash
make policy-sign SIGNER=<owner> KEY=<path to the owner's SSH private key>   # writes config/policy.sigs/<owner>.sig
make policy-verify                                                          # who signed the current policy.json
```

### Releases, rollback and backups

| Command | What it does |
|---|---|
| `make release-key` | Makes the Ed25519 key that signs releases (`var/keys`, mode 0600, never committed) |
| `make release` | From a clean checkout, writes and signs `var/releases/<id>/manifest.json`: commit, locks, config, code, model files and snapshots, the Hermes commit, model ids and the latest gate results |
| `make verify-release RELEASE=<id>` | Checks the signature, the id and every pinned file |
| `make deploy RELEASE=<id>` | Rollback or roll forward: verifies the release and checks it out into its own tree; a dry run unless `APPLY=1`, which restarts the stack from that tree with `SH_RELEASE_ID=<id>` |
| `make backup` | An encrypted copy of the gateway's content-free database in `var/backups` (key in `var/keys`, newest 14 kept; `BACKUP_DB` names the database, default `var/dev.db`) |
| `make restore-drill` | Restores the newest backup into a temporary folder and checks integrity, row counts and the audit chain; the log goes to `results/` |

Keep a copy of the backup key apart from the backups: without it they cannot be read.

### Deployment options

| Option | Command | What runs where |
|---|---|---|
| Whole stack on one host (tested) | `make up` | Gateway, Hermes API server, portal, Open WebUI and the on-device model as host processes; state under `var/` |
| Gateway in a container | `make docker` | The gateway (GLiNER and Whisper baked in, offline, non-root, read-only root file system) on an internal network with no route out, reading `.env`, and the egress proxy (`secure-hermes-egress-proxy`, ADR-39), the only way out: it lets the gateway reach the Core42 and Foundry hosts and the host's llama-server, refuses everything else, and publishes the gateway on 127.0.0.1:8787. Hermes and the portal then run on the host against it (`make hermes-chat`, or the portal with `SH_GATEWAY_URL`). Both containers have memory and process limits and health checks; the proxy starts once the gateway is healthy. To use the host's on-device model from the container, set `SH_DEVICE_MODEL_URL=http://host.docker.internal:8089/v1` in `.env` |

The gateway is the component that holds the provider keys and does all the masking, so it is the
one containerised. Hermes's tested setup is the pinned checkout. The architecture's per-user
runtime containers are not built (TRACEABILITY.md §3, §9). The image was built on the build laptop
on 9 December 2026 and rebuilt from the final code on 11 December (3.76 GB; pip installs `requirements-runtime.lock` with `--require-hashes`, so
every package file must match the SHA-256 in the lock; `python scripts/verify_gateway_image.py`
checks the model files against Hugging Face's hashes and the packages against the lock), and the
Compose stack ran live with it: `make isolation-check ARGS=--real`, 28 / 28 (EVALUATION §7d).

## Test

```bash
make check         # lint (ruff, actionlint), types (mypy) and the offline tests
```

```bash
make coverage      # the same tests with line coverage of the package
```

The offline tests replace Core42 and Foundry with scripted fakes, so every failure path is
deterministic. They need no keys and no network. They include Hypothesis property tests of
masking and restoration (`tests/test_properties.py`) and contract tests of every answer and error
shape against OpenAI's Chat Completions schema (`tests/test_contract.py`).

CI (`.github/workflows/ci.yml`) runs `make lint`, `make typecheck`, a check that both Compose
files parse, `make coverage` (which fails under 82% line coverage; it measures 85% there and 86% on macOS), the three commands below and
gitleaks on every push and pull request; each command also runs on its own:

| Command | What it runs |
|---|---|
| `make typecheck` | mypy on the whole package: 59 source files, no module exempt |
| `make sast` | Semgrep's Python rules on the package and scripts, in its own environment (`.venv-sast`); fails on any finding |
| `make audit-deps` | A CVE scan of both lock files (pip-audit against OSV); fails on a critical finding; report in `var/supply-chain/` |
| `make sbom` | A CycloneDX SBOM of the runtime lock in `var/supply-chain/` |

gitleaks runs in CI only, on the checked-out tree (not the history). The gate's own record is the
workflow run on GitHub for each commit; `results/ci-gate-2026-12-09.log` is a local run of the same
commands from 9 December that shows the gate failing on a test and a Semgrep finding, both fixed in
the commit after it.

One value in the history is worth knowing about: commit `8862bdf` (7 Dec) added three result files
that held a gateway runtime key (a random `SH_GATEWAY_KEYS` value for the loopback gateway on the
build laptop, not a provider key). The key was replaced, the files were cleaned, and
`tests/test_results_hygiene.py` now checks every result file for keys and local paths. The old
value is still in the Git history and opens nothing.

| Command | What it runs | Needs |
|---|---|---|
| `make test-live` | 3 tests against real Core42, Foundry and GLiNER (about 40 s) | keys |
| `make eval` | 96-item privacy, utility, latency and cost evaluation with an unmasked baseline (about 3 min) | keys |
| `make eval-attachments` | 48 memos × 6 file formats through the real pipeline (about 5 min) | keys |
| `make eval-precision` | Span precision: how much of what is masked is really sensitive (96 memos) | keys |
| `make eval-levels` | The 48-item labelled level set (FR1): confusion matrix, recall on Confidential+ | keys |
| `make frozen-set` | Checks that the frozen, held-out set (`eval/frozen/frozen-1000.jsonl`: 1,000 requests, 500 English and 500 Arabic) rebuilds byte for byte from its generator and matches its manifest | — |
| `make eval-frozen-levels` | FR1 on the frozen set: the real classifier and policy; nothing goes to the cloud; resumable (`ARGS="--out DIR"`, `--limit`, `--retry-errors`) | keys |
| `make eval-frozen-spans` | G3 on the frozen set: gold spans masked per language and type, and values masked that should not be; nothing goes to the cloud | keys |
| `make eval-frozen` | G2, G4, G5, NFR1, NFR2 on the frozen set: the masked arm and an unmasked baseline through the real gateway (`--judges` adds two blind LLM judges, a proxy for human reviewers) | keys |
| `make stress` | Portal → Hermes agent → gateway, sequential and 4 at once | `make up` |
| `make e2e-artifacts` | Files in (22 formats, three routes) and out (agent-written files, and Word, PDF, Excel with formulas, PowerPoint, HTML and Arabic made with `make_file`), sequential and 3 at once | `make up` |
| `make scenarios` | Multi-user scenarios through the portal's service API as two signed-in users: hidden content in files (comments, tracked changes, hidden text and sheets, notes, metadata, EXIF), multi-turn disclosure, encodings (hex, ROT13, reversed, spelled-out digits in English and Arabic, JSON, URLs), agent folders and prompt injection, cross-user access, outages, and the Open WebUI function itself | `make up` |
| `make adversarial` | Attacks: evasive layouts of identifiers, injection at the classifier and `<calc:>`, session and key isolation, malformed requests and hostile files, concurrency, Core42 and Foundry outages (a second gateway on :8790) | `make up` |
| `make clean-room` | Copies the repository into an empty folder and runs `make setup` and `make check` there, as an evaluator would | — |
| `make load` | NFR4: 20 sessions, 1 request/s, 30 minutes | a running gateway |
| `make submission` | The submission folder: every document as PDF, the diagrams, a zip of the committed source (needs pandoc, LibreOffice) | — |
| `make evidence` | The clean-room check, the live tests, coverage, the level, precision, text and attachment evaluations, stress, files in and out, the 30-minute load test and the adversarial test, in sequence, as in EVALUATION.md §0 (about 1 h 5 min on 11 December; about US$3 of Foundry calls, plus Core42). Run on their own: `make scenarios`, the frozen-set evaluations, `make obs-verify`, `make isolation-check`, `make restore-drill` | `make up` |

Each writes its results under `results/`; EVALUATION.md lists every run.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ConfigError: missing required environment variable` | `.env` incomplete | Fill in the keys listed in `.env.example`, or run with simulated models: `make up-offline` |
| `ConfigError: SH_ADMIN_KEYS must differ from SH_GATEWAY_KEYS` | The operator key is also a runtime key | Generate a separate operator key |
| `/readyz` 503 with `"ner": false` | GLiNER weights not cached and `HF_HUB_OFFLINE=1` | Fetch the models once (Install) |
| `/readyz` 503 with `"local_model": false` | Core42 unreachable or key invalid | Check `CORE42_*`. Until it is back every turn fails closed: answered by the on-device model if it runs, else refused with 503, by design |
| Every turn answered locally (`x-sh-lane: local`), Open ones too | Kill switch set in the policy (`egress_enabled: false`), or a Secret session | Check `config/policy.json` |
| Confidential and Sensitive turns answered locally, Open turns still on the cloud lane | Kill switch tripped automatically (two severe guard hits in an hour). It reroutes only masked-egress turns; Open turns hold nothing to protect and still go to the cloud model unmasked, through the guard | Reset with the operator key: `curl -X POST -H "Authorization: Bearer <SH_ADMIN_KEYS>" http://127.0.0.1:8787/admin/kill-switch/reset`, or `make kill-switch-reset`. A restart does not reset it (ADR-41) |
| `403 SH_FORBIDDEN` on the kill-switch reset | A runtime key was used | Use the operator key (`SH_ADMIN_KEYS`) |
| `503 SH_LOCAL_ONLY_UNAVAILABLE` | The turn may not go to the cloud lane, and no model that may answer it is up: a safeguard failed and no on-device model runs, or the local answer model failed too. The message says which | Start the on-device model (`scripts/device_model.sh`), or retry when the provider is back. The message states what was and was not sent |
| `503 SH_LOCAL_ONLY_UNAVAILABLE` on a Sovereign turn; `/readyz` `"device_model": false` | The on-device model is not running or is still loading | `scripts/device_model.sh` (or `… status`); nothing left this machine, and the gateway never falls back to a provider |
| `413 SH_BODY_TOO_LARGE` | The request body is over 100 MiB | Attach less in one message; nothing was read or sent |
| `421` from the portal, "unknown host" | The page was opened under a name the portal does not answer to | Use http://127.0.0.1:8080, or list the name in `SH_PORTAL_HOSTS` |
| `429 SH_BUSY` | More than 32 requests in progress at once (`admission.max_in_flight`) and no slot freed within `admission.busy_wait_s` (10 s) | Retry after the `Retry-After` seconds (Hermes's client does); raise the cap in `policy.json` if the host can take it |
| `429 SH_RATE_LIMITED` | Over 120 model calls in a minute for one key and user (`admission.per_principal_per_minute`) | Wait the `Retry-After` seconds; an agent turn makes up to 9 calls |
| Open WebUI: "Secure Hermes is not reachable: something other than the Secure Hermes portal answers at http://127.0.0.1:8080" | The portal is not running, and another server listens on port 8080 | `make up` (or start the portal); nothing was sent to that server |
| Open WebUI: "… the portal holds a different service key" | `SH_PORTAL_SERVICE_KEY` in `.env` changed after Open WebUI was set up | `make up` again: `scripts/webui_setup.py` updates the pipe |
| An answer shows `[withheld]` | The model wrote a placeholder this user may not see: one from another chat, or (for a signed-in user) a value only Hermes's system prompt holds, such as the server account's name (ADR-32) | Expected; write the value yourself if it is yours |
| A defence or security request is answered locally at "Confidential" | Core42's content filter refused to classify it; the gateway failed closed (ADR-27) | Expected with the stand-in |
| An attachment says "needs LibreOffice" / "needs ffmpeg" | The local converter is not installed | See Requirements |
| `413 SH_INPUT_TOO_LARGE` | Payload over `max_input_tokens` (24,000) | Start a new chat, attach less, or raise the cap in `policy.json` |
| `400 SH_SESSION_REQUIRED` | No session id | Send `X-SH-Session`, `?sh_session=` on the base URL, or `/s/<id>/v1` |
| `400 SH_BAD_JSON` / `SH_BAD_MESSAGES` | The body is not a JSON object, has invalid Unicode (a lone surrogate) or is nested too deeply; or a message, part or tool call is malformed | Fix the request; the message names the part |
| `500 SH_INTERNAL` | A bug: the gateway logged the traceback (no request content) and recorded the request as `FAILED` | See `var/gateway.log`; the request's receipt shows whether its masked text had already left |
| An upload answers `SH_DOC_TOO_MANY` | More than 10 files in one request | Send the rest in another request |
| `403 SH_DOC_MALWARE` | clamd found a signature in the file | Expected; the file was never parsed |
| `503 SH_DOC_SCANNER_UNAVAILABLE` | `SH_CLAMD_URL` is set but clamd is down, timed out, or stopped reading a file over its `StreamMaxLength` (25 MB by default) | Start clamd, or raise `StreamMaxLength` to 50M in `clamd.conf`; the file is blocked meanwhile |
| Gateway does not start: `PolicySignatureError` | `SH_POLICY_SIGNERS` is set and `policy.json` has fewer than `SH_POLICY_MIN_SIGNERS` valid signatures | Have the data owners sign it (`make policy-sign`); `make policy-verify` lists who did |
| `/readyz` shows `policy_rejected` | `policy.json` changed without enough signatures (the last signed version is still in force), or it no longer parses or holds a value of the wrong type (the last rules are in force with egress off) | Have it signed, fix the file, or revert the change |
| Gateway does not start: `ReleaseError` | `SH_RELEASE_ID` names a release whose signature, id or files do not verify | `make verify-release RELEASE=<id>`; unset `SH_RELEASE_ID` for a development run |
| `make up-offline`: "the running gateway uses the real models" | A gateway with real models is already on :8787 | `make down`, then `make up-offline` |
| Portal: "cross-origin request refused" | A page on another site posted to the portal | Use the portal itself at http://127.0.0.1:8080 |
| `make up`: "Open WebUI is not installed" | `.venv-webui` missing | `make webui-install`; the classic page on :8080 works without it |
| `make up`: "admin sign-in failed" | `var/webui` was created with another admin password | Use the old password, reset it under Admin Panel → Users, or remove `var/webui` (deletes Open WebUI's chats and accounts) |
| Open WebUI answers "Secure Hermes is not configured" or "not reachable" | The function has no service key, or the portal is down | `make webui-setup`, or `make down && make up` |
| Open WebUI shows no models | The Secure Hermes function is off, or you are not signed in as a user the admin added | Admin Panel → Functions: turn on "Secure Hermes"; `make webui-setup` |
| An Open WebUI agent says it may only use files inside `users/<id>/` | A signed-in user's agent asked for a file outside that user's folder (ADR-32) | Attach the file to the chat instead |
| `make up`: "hermes (Hermes Agent) is not installed" | Hermes missing | `make hermes-install`, and put `~/.local/bin` on `PATH` |
| `make up`: "Hermes API server did not become ready" | Port 8642 in use | `make down`, then check `var/hermes-api.log` |
| Portal status dot is red | A process stopped | Check `var/gateway.log` / `var/hermes-api.log`, then `make down && make up` |
| Hermes: "context window … below the minimum 64,000" | Hermes v0.14 minimum | `context_length: 64000` in `deploy/hermes/config.yaml` (already set) |

## Repository layout

```
secure_hermes/        gateway package, document service and its sandboxed worker, portal, the Open WebUI functions,
                      tracing, egress proxy, releases and backups (code map in docs/ARCHITECTURE.md)
config/               policy (and its signatures), model routes, dictionaries, allowlist, districts (versioned behaviour)
deploy/hermes/        Hermes Agent configuration pinned to the gateway, and the secure-files skill
deploy/webui/         Open WebUI settings (everything off but the Secure Hermes function)
deploy/observability/ collector, Prometheus and §K alert rules, Alertmanager, Grafana dashboard, Tempo, Loki
docker-compose*.yml   the gateway behind the egress proxy; the observability stack
tests/                unit, integration, property, contract, failure and live tests
scripts/              up/down, Hermes install, Open WebUI setup, on-device model, SIEM export, policy verification,
                      releases, backups, dependency audit, evaluations (frozen set too), stress, scenarios, files in and out, load, smoke, demo files
eval/                 the labelled level set; eval/frozen/: the frozen, held-out set of 1,000 requests and its generator
demo/                 tools that recorded the Initial Implementation's demo video (browser capture, assembly)
models/               the on-device model's GGUF files (not committed; see Requirements)
experiments/          §L experiments and the synthetic dataset generator
results/              evaluation outputs referenced by docs/EVALUATION.md
docs/                 report, traceability, decisions, architecture (+ diagrams), evaluation, AI usage, demo
.github/workflows/    CI: lint, types, Compose validity, offline tests with a coverage floor, SAST, secrets, CVE scan, SBOM
```

All names, organisations, accounts and identifiers in the code, tests and data are fictitious.
