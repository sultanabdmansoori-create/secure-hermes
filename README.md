# Secure Hermes: mask locally, reason globally

A privacy gateway between **Hermes Agent** and the cloud LLMs it calls. Hermes talks to the
gateway as if it were OpenAI. Each turn, the gateway:

1. finds sensitive spans (names, organisations, Emirates IDs, IBANs, amounts, dates…) in English and Arabic;
2. decides the classification level (Open / Confidential / Sensitive / Secret);
3. replaces every sensitive span with a typed session token (`[PERSON_1]`, `[AMOUNT_2] (higher amount)`);
4. sends only that masked text to the cloud model;
5. restores the original values in the answer, by code, from an encrypted session vault.

Attachments of every kind (PDF, Office, e-mail, databases, archives, images, scans, audio, video) are read
**locally** into text first, so the same masking applies; pixels and original files never leave. Hermes
writes output files itself with its own file tools. Secret turns, Sovereign turns and any turn where a
detector or check fails are answered by the local model instead. Nothing is sent out unmasked by mistake.

Implementation of the architecture document *Mask Locally, Reason Globally: Secure Hermes
Production Architecture* (25 Oct 2026).

| Document | Contents |
|---|---|
| [docs/DECISIONS.md](docs/DECISIONS.md) | **Implementation decisions** (Core42 as the local model, Azure Foundry as the cloud model, and every other change), plus the proposal-to-implementation traceability matrix |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Updated architecture diagram of what was actually built, state machine, sequence, code map |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Test results and measured privacy, utility, latency, load and cost |
| [docs/IMPLEMENTATION_REPORT.md](docs/IMPLEMENTATION_REPORT.md) | Implementation report (draft, 9 sections), also exported as `.docx` |
| [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) | Shot list for the 5–10 minute demo video |
| [docs/AI_USAGE.md](docs/AI_USAGE.md) | AI-assisted development declaration |
| [experiments/](experiments/README.md) | The §L validation experiments (EXP-1, EXP-2) and the synthetic dataset generator |

## Results at a glance

On 96 synthetic bilingual memos (840 sensitive spans), with real models end to end (details in [EVALUATION.md](docs/EVALUATION.md)):

| Measure | Result | Target |
|---|---|---|
| Sensitive spans that left the network | **0 / 840** (text) · **0 / 2,464** (288 attachments, 6 formats) | 0 |
| Tokens restored exactly | **322 / 322** | 100% |
| Answer accuracy vs. unmasked baseline | **100% vs 100%** (utility ratio 1.00) | ≥ 90% |
| End-to-end latency p95 | **3.2 s** | ≤ 20 s |
| Sustained load: 20 sessions for 30 min | **1.0 req/s** sustained for 30 min, 0.00% errors, p95 4.0 s | ≥ 1 req/s, p95 ≤ 20 s |
| Cloud cost per request | **US$0.0006** | < US$0.08 |
| End-to-end stress, portal → Hermes agent → gateway | **36 / 36** turns at concurrency 4, **0 leaks** (was 4 / 12 before ADR-23) | |
| Automated tests | **216 offline + 3 live, all passing** | |

## Which models it uses (and why)

| Lane | Model | Sees | Decision |
|---|---|---|---|
| Local | **Core42** `gpt-4o` (classify + find spans) and `gpt-5.1` (local-only answers) | Plaintext | [ADR-6](docs/DECISIONS.md#adr-6-local-lane-runs-on-core42-not-on-prem-vllm): stand-in for on-prem vLLM + Qwen3.5-9B |
| Cloud | **Azure AI Foundry** `gpt-6.1-sol` (Responses API), fallback `gpt-5.6-sol` | Masked text only | [ADR-7](docs/DECISIONS.md#adr-7-cloud-lane-runs-on-azure-ai-foundry-not-the-anthropic-and-openai-apis): stand-in for Claude Sonnet 5.5 + OpenAI direct |

> **Use synthetic data only.** In this build the local lane is a third-party sovereign cloud
> (Core42), so plaintext of masked and local-only turns is processed outside the organisation.
> See ADR-6 for what that means and how to swap in an on-prem model.

## Requirements

- macOS or Linux, Python 3.12, [uv](https://docs.astral.sh/uv/) (or pip)
- About 2 GB of disk for the GLiNER model (`urchade/gliner_multi_pii-v1`, CPU is enough)
- For attachments: LibreOffice (legacy and OpenDocument formats), ffmpeg (audio, video), Tesseract with Arabic data (OCR fallback); the Whisper `small` model is downloaded once
- A Core42 API key with `gpt-4o` and `gpt-5.1` deployments
- An Azure AI Foundry resource with `gpt-6.1-sol` and `gpt-5.6-sol` deployments
- Hermes Agent (`hermes`, v0.14+) for `make up`, `make hermes-chat` and `make hermes-demo`; Docker (optional) for the container

## Install and configure

```bash
make setup
```

`make setup` creates `.venv` and installs the pinned `requirements.lock`. It also copies `.env.example` to `.env` if there isn't one.

Edit `.env`:
- `CORE42_API_KEY`
- `AZURE_FOUNDRY_ENDPOINT` and `AZURE_FOUNDRY_API_KEY`
- `SH_GATEWAY_KEYS`: any random string; Hermes uses it to call the gateway

Generate a gateway key:

```bash
python3 -c "import secrets; print('sh-' + secrets.token_urlsafe(24))"
```

The first run downloads the GLiNER weights once. To pre-fetch them while online:

```bash
HF_HUB_OFFLINE=0 .venv/bin/python -c "from gliner import GLiNER; GLiNER.from_pretrained('urchade/gliner_multi_pii-v1')"
```

Behaviour that reviewers should be able to read lives in `config/` and is versioned:

| File | Contents |
|---|---|
| `config/policy.json` | Level routing, rule floors, label markings, tools allowed per level, limits, and the `egress_enabled` kill switch (hot-reloaded) |
| `config/models.json` | Local and cloud model routes and prices |
| `config/dictionaries/*.json` | Terms always masked (codenames) |
| `config/allowlist.json` | Public names never masked by NER |

## Use it

### In the browser (recommended): the AIN-style web app

```bash
make up
```

This starts three processes and prints when each is ready (about 30 s, mostly loading GLiNER):

| Process | Port | Role |
|---|---|---|
| Gateway | :8787 | The privacy gateway |
| Hermes Agent API server | :8642 | Isolated `HERMES_HOME` under `var/`; your `~/.hermes` is untouched |
| Portal | :8080 | The chat page |

Open **http://127.0.0.1:8080**. The interface follows the AIN Agentic Platform's Assistant:

| Feature | How it works |
|---|---|
| **Agent / Chat** | Agent can use Hermes's tools (read your files, write output files); Chat answers directly |
| **+ Files & sources** | Click, drag and drop, or paste. Every file is read locally and shows its type, pages and label (table below) |
| **Answer chips** | Level, cloud or local lane, how many values were masked, cost, time |
| **Thinking** | While Hermes works: the model's reasoning, live, and each tool step (read, write, edit) with a tick when done. Afterwards it folds into "Thought for N s · K steps". The reasoning is GPT-6.1's own summary, with the real values put back on this machine (ADR-21) |
| **How was this built?** | For every model call: level and why, what was masked, and **exactly what the cloud model saw** |
| **Output files** | Ask for a file ("create a brief as brief.md"). Hermes writes it with its own file tools, a link appears under the answer, and it is listed in the **Library** |
| **Sovereign** | Answers only from the local model; nothing leaves |
| **Temporary** | The chat is not saved (others are kept in this browser only) |
| **ع / ◐** | Arabic interface (right to left) and light/dark theme |

When you're done:

```bash
make down
```

![Portal: restored answer and what the cloud model saw](docs/images/portal-en.jpg)

![Portal: the model's thinking and Hermes's tool steps, above the answer and the file it wrote](docs/images/portal-thinking.jpg)

#### Attachments

| Type | Read with |
|---|---|
| PDF (text and scanned), Word, Excel, PowerPoint | pypdf / python-docx / openpyxl / python-pptx; scans by the local vision model |
| .doc, .xls, .ppt, OpenDocument, RTF | converted locally by LibreOffice (must be installed) |
| E-mail (.eml, Outlook .msg) | headers, body and attachments, recursively |
| HTML, XML, SVG, JSON, CSV, Markdown, code, text, EPUB | text extraction (scripts dropped, entities never expanded) |
| SQLite databases, Parquet | schema and the first rows of each table, read-only |
| ZIP, TAR, gzip | unpacked in memory with zip-bomb, member and depth limits |
| Images and photos | local vision model: exact text, a description, and flags for faces, signatures, stamps and ID documents; Tesseract offline fallback |
| Audio and video | transcribed offline with ffmpeg + Whisper; video key frames described |
| Executables, RAR/7z, password-protected files | refused with a clear message |

Office and PDF sensitivity labels (Microsoft Purview) and markings like "CONFIDENTIAL" in headers set the level. A signature or stamp in an image raises the level to Confidential, and an ID document to Sensitive.

### In the terminal with Hermes

Start the gateway on its own:

```bash
make run
```

`GET /readyz` on http://127.0.0.1:8787 reports when it is ready.

Then, in another terminal, chat with Hermes through the gateway:

```bash
make hermes-chat
```

Or use Hermes's own web dashboard and chat, pinned to the gateway, on http://127.0.0.1:9119:

```bash
make hermes-ui
```

Hermes in any of these forms can read local files of every type through the `secure_docs` MCP tool (limited to your Desktop, Documents, Downloads and `var/`), and write files into `var/workspace`.

Or ask Hermes one question and print what the gateway recorded:

```bash
make hermes-demo
```

Then, in another terminal, run one English (streamed) and one Arabic request end to end:

```bash
make smoke
```

Call it yourself:

```bash
curl -s http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer $(grep ^SH_GATEWAY_KEYS= .env | cut -d= -f2)" \
  -H "X-SH-Session: demo-1" -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Aisha Al Suwaidi approved AED 58,405,000 for Oryx Gate Facilities on 27 July 2027. Who approved what?"}]}' -i
```

The response headers say which lane answered (`x-sh-lane: cloud|local`) and the level (`x-sh-level`).


### Docker

```bash
make docker
```

This builds the image (GLiNER baked in) and starts it bound to 127.0.0.1:8787. It reads `.env`.

## Test

```bash
make test
```

84 offline tests (about 2 s). Core42 and Foundry are replaced by scripted fakes, so every failure path is deterministic.

```bash
make test-live
```

3 tests against the real Core42 and Foundry, with the real GLiNER (about 40 s).

```bash
make eval
```

The full 96-item privacy, utility, latency and cost evaluation, about 2 minutes. It writes `results/eval-<timestamp>/`.

```bash
make eval-quick
```

The same evaluation on 16 items.

```bash
make load
```

The NFR4 load test: 20 sessions, 1 request/s, 30 minutes, against a running gateway.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ConfigError: missing required environment variable` | `.env` incomplete | Fill in the keys listed in `.env.example` |
| `/readyz` 503 with `"ner": false` | GLiNER weights not cached and `HF_HUB_OFFLINE=1` | Pre-fetch the model (see Install) |
| `/readyz` 503 with `"local_model": false` | Core42 unreachable or key invalid | Check `CORE42_*`; Confidential+ turns are blocked until it is back, by design |
| Every turn answered locally (`x-sh-lane: local`) | Kill switch on (`egress_enabled: false`), tripped automatically, or Secret session | Check `config/policy.json`. To reset a tripped switch: `POST /admin/kill-switch/reset`. Secret sessions stay local. |
| `503 SH_LOCAL_ONLY_UNAVAILABLE` | The turn must stay local and Core42 is down | Retry when Core42 is back. Nothing was sent anywhere. |
| An attachment says "needs LibreOffice" / "needs ffmpeg" | The local converter is not installed | `brew install --cask libreoffice` / `brew install ffmpeg` |
| `413 SH_INPUT_TOO_LARGE` | Payload over `max_input_tokens` (8,000) | Shorten the conversation or raise the cap in `policy.json` |
| `400 SH_SESSION_REQUIRED` | No session id | Send `X-SH-Session`, or put `?sh_session=` on the base URL (Hermes) |
| `make up`: "Hermes API server did not become ready" | Port 8642 in use, or Hermes not installed | `make down`, then check `var/hermes-api.log` |
| Portal shows "Hermes" or "Gateway" in red | That process stopped | Check `var/hermes-api.log` / `var/gateway.log`, then `make down && make up` |
| Hermes: "context window … below the minimum 64,000" | Hermes v0.14 minimum | `context_length: 64000` in `deploy/hermes/config.yaml` (already set) |

## Repository layout

```
secure_hermes/        gateway package and portal (see docs/ARCHITECTURE.md for the code map)
config/               policy, model routes, dictionaries, allowlist (versioned behaviour)
tests/                unit, integration, property, failure and live tests
scripts/              up/down, evaluate, loadtest, smoke, Hermes demo and chat
deploy/hermes/        Hermes Agent configuration pinned to the gateway
experiments/          §L experiments and the synthetic dataset generator
results/              evaluation outputs referenced by docs/EVALUATION.md
docs/                 decisions, architecture (+ rendered diagrams), evaluation, report, demo script
```

All names, organisations, accounts and identifiers in the code, tests and data are fictitious.
