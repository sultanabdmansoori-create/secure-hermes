# Secure Hermes: mask locally, reason globally

A privacy gateway between **Hermes Agent** and the cloud LLMs it calls. Hermes talks to the
gateway as if it were OpenAI. Each turn, the gateway:

1. finds sensitive spans (names, organisations, Emirates IDs, IBANs, amounts, dates…) in English and Arabic;
2. decides the classification level (Open / Confidential / Sensitive / Secret);
3. replaces every sensitive span with a typed session token (`[PERSON_1]`, `[AMOUNT_2] (higher amount)`);
4. sends only that masked text to the cloud model;
5. restores the original values in the answer, by code, from an encrypted session vault.

Secret turns, image turns, and any turn where a detector or check fails are answered by the local
model instead. Nothing is sent out unmasked by mistake.

Implementation of the architecture document *Mask Locally, Reason Globally: Secure Hermes
Production Architecture* (25 Oct 2026).

| Document | Contents |
|---|---|
| [docs/DECISIONS.md](docs/DECISIONS.md) | **Implementation decisions** (Core42 as the local model, Azure Foundry as the cloud model, and every other change), plus the proposal-to-implementation traceability matrix |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Updated architecture diagram of what was actually built, state machine, sequence, code map |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Test results and measured privacy, utility, latency and cost |
| [docs/AI_USAGE.md](docs/AI_USAGE.md) | AI-assisted development declaration |
| [experiments/](experiments/README.md) | The §L validation experiments (EXP-1, EXP-2) and the synthetic dataset generator |

## Results at a glance

On 96 synthetic bilingual memos (840 sensitive spans), with real models end to end (details in [EVALUATION.md](docs/EVALUATION.md)):

| Measure | Result | Target |
|---|---|---|
| Sensitive spans that left the network | **0 / 840** | 0 |
| Tokens restored exactly | **322 / 322** | 100% |
| Answer accuracy vs. unmasked baseline | **100% vs 100%** (utility ratio 1.00) | ≥ 90% |
| End-to-end latency p95 | **3.2 s** | ≤ 20 s |
| Cloud cost per request | **US$0.0006** | < US$0.08 |
| Automated tests | **84 offline + 3 live, all passing** | |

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
- A Core42 API key with `gpt-4o` and `gpt-5.1` deployments
- An Azure AI Foundry resource with `gpt-6.1-sol` and `gpt-5.6-sol` deployments
- Optional: Hermes Agent (`hermes`) for the agent demo; Docker for the container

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

## Run

```bash
make run
```

This starts the gateway on http://127.0.0.1:8787 and waits for GLiNER to load. `GET /readyz` reports when it is ready.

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

### With the real Hermes Agent

```bash
make hermes-demo
```

This runs Hermes v0.14 in an isolated `HERMES_HOME` (`var/hermes-home`; your `~/.hermes` is untouched). Its only model provider is the gateway (`deploy/hermes/config.yaml`). It asks one question and prints the content-free record the gateway kept for that session.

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

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ConfigError: missing required environment variable` | `.env` incomplete | Fill in the keys listed in `.env.example` |
| `/readyz` 503 with `"ner": false` | GLiNER weights not cached and `HF_HUB_OFFLINE=1` | Pre-fetch the model (see Install) |
| `/readyz` 503 with `"local_model": false` | Core42 unreachable or key invalid | Check `CORE42_*`; Confidential+ turns are blocked until it is back, by design |
| Every turn answered locally (`x-sh-lane: local`) | Kill switch on (`egress_enabled: false`), tripped automatically, or Secret session | Check `config/policy.json`. To reset a tripped switch: `POST /admin/kill-switch/reset`. Secret sessions stay local. |
| `503 SH_LOCAL_ONLY_UNAVAILABLE` | The turn must stay local and Core42 is down | Retry when Core42 is back. Nothing was sent anywhere. |
| `413 SH_INPUT_TOO_LARGE` | Payload over `max_input_tokens` (8,000) | Shorten the conversation or raise the cap in `policy.json` |
| `400 SH_SESSION_REQUIRED` | No session id | Send `X-SH-Session`, or put `?sh_session=` on the base URL (Hermes) |
| Hermes: "context window … below the minimum 64,000" | Hermes v0.14 minimum | `context_length: 64000` in `deploy/hermes/config.yaml` (already set) |

## Repository layout

```
secure_hermes/        gateway package (see docs/ARCHITECTURE.md for the code map)
config/               policy, model routes, dictionaries, allowlist (versioned behaviour)
tests/                unit, integration, property, failure and live tests
scripts/              evaluate.py, smoke.py, hermes_demo.sh
deploy/hermes/        Hermes Agent configuration pinned to the gateway
experiments/          §L experiments and the synthetic dataset generator
results/              evaluation outputs referenced by docs/EVALUATION.md
docs/                 decisions, architecture, evaluation, AI-usage declaration
```

All names, organisations, accounts and identifiers in the code, tests and data are fictitious.
