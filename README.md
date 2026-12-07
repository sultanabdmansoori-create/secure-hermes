# Secure Hermes: mask locally, reason globally

A privacy gateway between **Hermes Agent** and the cloud LLMs it calls. Hermes talks to the
gateway as if it were OpenAI. Each turn, the gateway:

1. reads any attached file locally into text;
2. decides the classification level (Open / Confidential / Sensitive / Secret);
3. finds sensitive spans (names, organisations, Emirates IDs, IBANs, amounts, dates…) in English and Arabic;
4. replaces each one with a typed session token (`[PERSON_1]`, `[AMOUNT_2] (higher amount)`);
5. sends only that masked text to the cloud model;
6. restores the original values in the answer, by code, from an encrypted session vault.

Secret turns, Sovereign turns, and any turn where a detector or check fails are answered on the
local lane instead; nothing is sent out unmasked. Hermes writes output files with its own file
tools, and the files hold the real values; the cloud model only ever wrote tokens.

This repository implements the architecture document *Mask Locally, Reason Globally: Secure
Hermes Production Architecture* (25 Oct 2026).

> **Use synthetic data only.** Two managed services stand in for parts of the architecture.
> Core42 (a UAE sovereign cloud) replaces the on-prem local model and **receives plaintext**.
> Azure AI Foundry (GPT-6.1 Sol) replaces the Anthropic/OpenAI APIs and receives masked text
> only. See [ADR-6 and ADR-7](docs/DECISIONS.md).

| Document | Contents |
|---|---|
| [docs/SUBMISSION.md](docs/SUBMISSION.md) | **Start here when grading:** every required artifact and rubric criterion mapped to its file |
| [docs/IMPLEMENTATION_REPORT.md](docs/IMPLEMENTATION_REPORT.md) | The implementation report (9 sections), also as `docs/Secure_Hermes_Implementation_Report.docx` |
| [docs/TRACEABILITY.md](docs/TRACEABILITY.md) | **Proposal-to-implementation matrix**: every requirement, component, interface and commitment, with its status (Completed / Partial / Modified / Simulated / Not implemented) and evidence |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Every implementation decision (ADR-6 to ADR-35): what changed, why, what it costs |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | The architecture as built: components and trust boundary, state machine, sequence, code map |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Tests and measured privacy, utility, level accuracy, latency, load, cost; every run with its file |
| [docs/AI_USAGE.md](docs/AI_USAGE.md) | Contribution and AI-usage declaration |
| [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) | Shot list for the demo video |
| [experiments/](experiments/README.md) | The §L validation experiments (EXP-1, EXP-2) and the synthetic dataset generator |

## Results at a glance

Final build, 12 November 2026, real models end to end, synthetic bilingual data
([EVALUATION.md §0](docs/EVALUATION.md)); `make evidence` reruns all of it:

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

## Requirements

| Need | For | Install |
|---|---|---|
| macOS or Linux, Python 3.12, [uv](https://docs.astral.sh/uv/) | everything | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| A **Core42** API key with `gpt-4o` and `gpt-5.1` deployments | the local lane (classifier, vision, local answers); not needed in offline mode | — |
| An **Azure AI Foundry** resource with `gpt-6.1-sol` and `gpt-5.6-sol` deployments | the cloud lane; not needed in offline mode | — |
| About 2 GB of disk | GLiNER (`urchade/gliner_multi_pii-v1`) and Whisper `small`, on CPU | downloaded once (below) |
| **Hermes Agent v0.14.0** at the pinned commit, and git | `make up`, `make hermes-chat`, `make hermes-ui` | `make hermes-install` |
| LibreOffice, ffmpeg, Tesseract with Arabic | legacy Office/OpenDocument/RTF, audio/video, OCR fallback; PDFs and computed formulas in files the agent makes | macOS: `brew install --cask libreoffice && brew install ffmpeg tesseract tesseract-lang`; Ubuntu: `sudo apt install libreoffice-core ffmpeg tesseract-ocr tesseract-ocr-ara` |
| Open WebUI 0.13.5 (optional) | the multi-user interface on :8090 | `make webui-install` (its own environment, `.venv-webui`) |
| llama.cpp and `models/Qwen3.5-9B-Q4_K_M.gguf` (5.7 GB), about 8 GB of free memory (optional) | strict Sovereign turns answered on this machine (ADR-33) | macOS: `brew install llama.cpp`; put the GGUF file in `models/` |
| Docker (optional) | the gateway container | — |

No GPU is needed (the optional on-device model uses Apple silicon's GPU through Metal). Without the two API keys the gateway refuses to start, unless it runs in
**offline mode** with simulated models (below); the offline tests need no keys either.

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
-e . --no-deps`.

```bash
make hermes-install
```

This installs Hermes Agent at the pinned commit (v0.14.0) from its own hash-verified lock file,
into `~/.hermes/hermes-agent`, and adds a `hermes` launcher in `~/.local/bin`.

```bash
make webui-install
```

This installs Open WebUI 0.13.5 into its own environment, `.venv-webui` (about 1.5 GB; it is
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

Edit `.env` (the last three are already random after `make setup`):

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

Behaviour that reviewers should be able to read lives in versioned files:

| File | Contents |
|---|---|
| `config/policy.json` | Level routing, rule floors, label markings, tools allowed per level, workspace tools, limits, confidence threshold, and the `egress_enabled` kill switch (hot-reloaded) |
| `config/models.json` | Local and cloud model routes, reasoning effort, prices |
| `config/dictionaries/*.json`, `config/allowlist.json` | Terms always masked (codenames); public names never masked by NER |
| `deploy/hermes/config.yaml` | Hermes pinned to the gateway: main model, all auxiliary tasks, toolsets, the file reader |
| `deploy/webui/open-webui.env` | Open WebUI's settings: every model, search, code, web-fetch, memory and tool-server route off, so the Secure Hermes function is its only way to a model; no self sign-up; admins cannot read users' chats |
| `secure_hermes/webui/*.py` | The two Open WebUI functions (the Secure Hermes models and the Sovereign toggle), installed from here at every start |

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
| On-device model (llama-server) | :8089 | Qwen3.5-9B for Sovereign turns (ADR-33). Started when llama.cpp and the model file are present; `SH_NO_DEVICE=1` skips it |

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
| **Attachments** | Files and images are read and masked on this machine by the gateway's document service (every type in the table below), not by Open WebUI |
| **Files the agent writes** | Attached to the answer for download, and kept in the user's folder (`var/workspace/users/<id>/`) |
| **Sovereign** (shield in the message box) | The turn is answered on the local lane only; nothing goes to the cloud model. With the on-device model running, nothing leaves this machine at all: the status line says "on this device only" |
| Titles, tags, follow-up suggestions | Made on this machine without any model call, so nothing about a chat leaves for them |

`make up` installs the two functions from `secure_hermes/webui/` and sets up the models every
time it starts (`scripts/webui_setup.py`; `make webui-setup` re-runs it). Edit the functions in
this repository, not in Open WebUI's editor. Open WebUI keeps chat history (restored text) in
`var/webui/webui.db` on this machine.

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
| **Sovereign** | Answered on the local lane only; nothing goes to the cloud model. With the on-device model running (`make up` starts it when it can), nothing leaves the machine: Core42 is not called, Qwen3.5-9B on llama.cpp answers, and the receipt names `local:device:qwen3.5-9b` (ADR-33); otherwise Core42 answers |
| **Temporary** | The chat is not saved (others are kept in this browser only) |
| **ع / ◐** | Arabic interface (right to left) and light/dark theme |

Try the example cards, or generate synthetic files to upload with `make demo-files` (they land
in `var/demo`). Stop everything with `make down`.

![Portal: restored answer and what the cloud model saw](docs/images/portal-en.jpg)

![Portal: the model's thinking and Hermes's tool steps, above the answer and the file it wrote](docs/images/portal-thinking.jpg)

#### Attachments

| Type | Read with |
|---|---|
| PDF (text and scanned), Word, Excel, PowerPoint | pypdf / python-docx / openpyxl / python-pptx; scans by the local vision model |
| .doc, .xls, .ppt, OpenDocument, RTF | converted locally by LibreOffice |
| E-mail (.eml, Outlook .msg) | headers, body and attachments, recursively |
| HTML, XML, SVG, JSON, CSV, Markdown, code, text, EPUB | text extraction (scripts dropped, entities never expanded) |
| SQLite databases, Parquet | schema and the first rows of each table, read-only |
| ZIP, TAR, gzip | unpacked in memory with zip-bomb, member and depth limits |
| Images and photos | local vision model: exact text, a description, and flags for faces, signatures, stamps and ID documents; Tesseract fallback |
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

### Strict Sovereign mode (on-device model)

Needs llama.cpp (`brew install llama.cpp`) and `models/Qwen3.5-9B-Q4_K_M.gguf` (5.7 GB). `make up`
starts it when both are present; on its own, `scripts/device_model.sh` (or `make device-model`)
starts llama-server on 127.0.0.1:8089 with every layer on the GPU, thinking off and 40,960 tokens
per request, and `scripts/device_model.sh stop` stops it. The gateway uses it when
`SH_DEVICE_MODEL_URL=http://127.0.0.1:8089/v1` is set (`make up` sets it; optionally
`SH_DEVICE_MODEL_NAME`, default `qwen3.5-9b`). Sovereign turns are then classified by rules,
dictionaries and GLiNER only and answered on this machine; `/readyz` shows `"device_model"`.
Without it, Sovereign uses Core42 as before. Not yet covered: images uploaded with the classic
page's "+ Files & sources" are still read by Core42, and Hermes's auxiliary calls (titles,
compression) carry no Sovereign marker.

### Monitoring and audit export

`curl http://127.0.0.1:8787/metrics` gives Prometheus metrics (content-free: requests by lane,
level and decision, refusals, admission, guard hits, kill switch, latency, cloud cost; scrape on
loopback). `curl -H "Authorization: Bearer <SH_ADMIN_KEYS>"
"http://127.0.0.1:8787/admin/audit/export?since=0&limit=1000"` gives the audit chain as NDJSON.
`.venv/bin/python scripts/siem_export.py` polls it every 30 s into `var/siem/audit.jsonl` for a log
forwarder (`--once --out -` for one pass to stdout); a `siem_export.chain_broken` line means an
audit row was altered (ADR-34).

### Deployment options

| Option | Command | What runs where |
|---|---|---|
| Whole stack on one host (tested) | `make up` | Gateway, Hermes API server, portal, Open WebUI and the on-device model as host processes; state under `var/` |
| Gateway in a container | `make docker` | The gateway (GLiNER and Whisper baked in, offline, non-root, read-only root file system) on 127.0.0.1:8787, reading `.env`. Hermes and the portal then run on the host against it (`make hermes-chat`, or the portal with `SH_GATEWAY_URL`) |

The gateway is the component that holds the provider keys and does all the masking, so it is the
one containerised. Hermes's tested setup is the pinned checkout. The architecture's per-user
runtime containers are not built (TRACEABILITY.md §3, §9).

## Test

```bash
make check         # lint (ruff) + the offline tests, about 40 s; this is what CI runs
```

```bash
make coverage      # the same tests with line coverage of the package
```

The offline tests replace Core42 and Foundry with scripted fakes, so every failure path is
deterministic. They need no keys and no network.

| Command | What it runs | Needs |
|---|---|---|
| `make test-live` | 3 tests against real Core42, Foundry and GLiNER (about 40 s) | keys |
| `make eval` | 96-item privacy, utility, latency and cost evaluation with an unmasked baseline (about 3 min) | keys |
| `make eval-attachments` | 48 memos × 6 file formats through the real pipeline (about 15 min) | keys |
| `make eval-precision` | Span precision: how much of what is masked is really sensitive (96 memos) | keys |
| `make eval-levels` | The 48-item labelled level set (FR1): confusion matrix, recall on Confidential+ | keys |
| `make stress` | Portal → Hermes agent → gateway, sequential and 4 at once | `make up` |
| `make e2e-artifacts` | Files in (22 formats, three routes) and out (agent-written files, and Word, PDF, Excel with formulas, PowerPoint, HTML and Arabic made with `make_file`), sequential and 3 at once | `make up` |
| `make scenarios` | Multi-user scenarios through the portal's service API as two signed-in users: hidden content in files (comments, tracked changes, hidden text and sheets, notes, metadata, EXIF), multi-turn disclosure, encodings (hex, ROT13, reversed, spelled-out digits in English and Arabic, JSON, URLs), agent folders and prompt injection, cross-user access, outages, and the Open WebUI function itself | `make up` |
| `make adversarial` | Attacks: evasive layouts of identifiers, injection at the classifier and `<calc:>`, session and key isolation, malformed requests and hostile files, concurrency, Core42 and Foundry outages (a second gateway on :8790) | `make up` |
| `make clean-room` | Copies the repository into an empty folder and runs `make setup` and `make check` there, as an evaluator would | — |
| `make load` | NFR4: 20 sessions, 1 request/s, 30 minutes | a running gateway |
| `make submission` | The submission folder: every document as PDF, the diagrams, a zip of the committed source (needs pandoc, LibreOffice) | — |
| `make evidence` | The clean-room check, coverage and every evaluation above, in sequence, as in EVALUATION.md §0 (about 1 h 30 min; about US$3 of Foundry calls, plus Core42) | `make up` |

Each writes its results under `results/`; EVALUATION.md lists every run.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ConfigError: missing required environment variable` | `.env` incomplete | Fill in the keys listed in `.env.example`, or run with simulated models: `make up-offline` |
| `ConfigError: SH_ADMIN_KEYS must differ from SH_GATEWAY_KEYS` | The operator key is also a runtime key | Generate a separate operator key |
| `/readyz` 503 with `"ner": false` | GLiNER weights not cached and `HF_HUB_OFFLINE=1` | Fetch the models once (Install) |
| `/readyz` 503 with `"local_model": false` | Core42 unreachable or key invalid | Check `CORE42_*`; Confidential+ turns are refused until it is back, by design |
| Every turn answered locally (`x-sh-lane: local`), Open ones too | Kill switch set in the policy (`egress_enabled: false`), or a Secret session | Check `config/policy.json` |
| Confidential and Sensitive turns answered locally, Open turns still on the cloud lane | Kill switch tripped automatically (two severe guard hits in an hour). It reroutes only masked-egress turns; Open turns hold nothing to protect and still go to the cloud model unmasked, through the guard | Reset with the operator key: `curl -X POST -H "Authorization: Bearer <SH_ADMIN_KEYS>" http://127.0.0.1:8787/admin/kill-switch/reset`, or a gateway restart |
| `403 SH_FORBIDDEN` on the kill-switch reset | A runtime key was used | Use the operator key (`SH_ADMIN_KEYS`) |
| `503 SH_LOCAL_ONLY_UNAVAILABLE` | The turn must stay local and Core42 is down | Retry when Core42 is back; nothing was sent anywhere |
| `503 SH_LOCAL_ONLY_UNAVAILABLE` on a Sovereign turn; `/readyz` `"device_model": false` | The on-device model is not running or is still loading | `scripts/device_model.sh` (or `… status`); nothing was sent anywhere, and the gateway never falls back to Core42 |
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
| `500 SH_INTERNAL` | A bug: the gateway logged the traceback (no request content) | See `var/gateway.log`; nothing was sent to the cloud model for that request |
| An upload answers `SH_DOC_TOO_MANY` | More than 10 files in one request | Send the rest in another request |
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
secure_hermes/        gateway package, document service, portal and the Open WebUI functions (code map in docs/ARCHITECTURE.md)
config/               policy, model routes, dictionaries, allowlist (versioned behaviour)
deploy/hermes/        Hermes Agent configuration pinned to the gateway, and the secure-files skill
deploy/webui/         Open WebUI settings (everything off but the Secure Hermes function)
tests/                unit, integration, property, failure and live tests
scripts/              up/down, Hermes install, Open WebUI setup, on-device model, SIEM export, evaluations, stress, scenarios, files in and out, load, smoke, demo files
eval/                 the labelled level set
experiments/          §L experiments and the synthetic dataset generator
results/              evaluation outputs referenced by docs/EVALUATION.md
docs/                 report, traceability, decisions, architecture (+ diagrams), evaluation, AI usage, demo
.github/workflows/    CI: lint and offline tests
```

All names, organisations, accounts and identifiers in the code, tests and data are fictitious.
