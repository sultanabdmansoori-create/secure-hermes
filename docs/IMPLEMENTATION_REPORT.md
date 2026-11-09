---
title: "Secure Hermes: Implementation Report"
subtitle: "Mask Locally, Reason Globally: from architecture to a working, tested system"
date: "8 November 2026"
---

> **Draft prepared with an AI coding agent from the repository's code, tests and results.**
> The team must review every claim, complete section 9 (individual contributions), and adjust
> the wording to their own voice before submission.

# 1. Executive summary

**Objective.** Let staff use frontier cloud models (GPT, Claude) on Confidential, Sensitive and Secret government work without the sensitive content leaving the organisation. The approach is the one the architecture document set out:
- a local step replaces each sensitive span with a typed token that keeps its role (`[PERSON_1]`, `[AMOUNT_2] (higher amount)`);
- the cloud model reasons over the masked text;
- code restores the originals from an encrypted session vault.

**Implemented solution.** A privacy gateway that Hermes Agent uses as its only model provider (OpenAI-compatible). Behind it, a deterministic state machine:
1. classifies each turn (labels, rule floors, a local classifier with log-prob confidence);
2. detects spans (UAE rules with checksums, dictionaries, GLiNER, an Arabic head-noun rule, the local model's residual spans);
3. masks them, adding rank tags for amounts and dates;
4. runs a two-stage egress guard;
5. streams the masked payload to the cloud model;
6. restores the answer, including tokens split across stream chunks, tool-call arguments and `<calc:>` formulas.

Every failure fails closed: the turn is answered by the local model or blocked, never passed through unmasked. Attachments of every type (PDF, Office, e-mail, databases, archives, images, scans, audio, video) are read locally into labelled text, so the same masking covers every modality. A web app on the AIN Agentic Platform's Assistant UI/UX sits in front of Hermes, with attachments, a per-answer "How was this built?" trace, Sovereign mode, Arabic, and a Library of the files Hermes writes.

**Key outcomes** (synthetic bilingual data, real models end to end; section 5):

| Metric | Result | Target |
|---|---|---|
| Sensitive spans that left the network | **0 / 840** (held-out: 0 / 829) | 0 |
| Tokens restored exactly | **100%** (322 / 322) | 100% |
| Accuracy vs. unmasked baseline | **100% vs 100%**, utility ratio 1.00 | ≥ 90% |
| End-to-end latency p95 | **3.2 s** (single turn) | ≤ 20 s |
| Sustained load: 20 sessions, 1 req/s, 30 min | **1.0 req/s** sustained for 30 min, 0.00% errors, p95 4.0 s | ≥ 1 req/s |
| Attachments: values leaked across 288 files in 6 formats | **0 / 2,464**; extraction recall 100% for Office, EN PDF and images | 0 |
| Cloud cost per request | **US$0.0006** | < US$0.08 |
| Automated tests | 216 offline + 3 live, all passing | |

**The two main deviations,** both decided by the team for this deliverable:
- **Local lane:** Core42 (UAE sovereign cloud) stands in for the on-prem GPU model.
- **Cloud lane:** Azure AI Foundry (GPT-6.1 Sol) stands in for the Anthropic and OpenAI APIs.

Section 2 states what each costs.

# 2. Proposal alignment

## 2.1 Implemented requirements

Fully implemented and tested:
- the classification trigger (FR1, text only);
- exact restoration with withholding of unknown and foreign tokens (FR3);
- fail-closed behaviour on every failure path (FR4);
- typed tokens with local rank tags (ADR-2);
- graded level profiles (ADR-5);
- the two-stage egress guard;
- policy-controlled tool authorisation;
- the kill switch;
- content-free audit with a hash chain;
- 24-hour vault retention (NFR7).

Hermes is pinned to the gateway (FR5) through configuration. The full matrix with evidence for each item is in `docs/DECISIONS.md`.

## 2.2 Deviations and justifications

| # | Change | Justification | Cost |
|---|---|---|---|
| ADR-6 | Local lane = **Core42** `gpt-4o` (classify + spans) and `gpt-5.1` (local answers) instead of Qwen3.5-9B on vLLM | No GPU host. Core42 runs in the UAE and supports strict JSON schema with log-probs (verified live). | **Plaintext of masked and local-only turns is processed by a third party.** Acceptable for synthetic data only. Swap path: one client file. |
| ADR-7 | Cloud lane = **Azure Foundry** GPT-6.1 Sol (Responses API) with GPT-5.6 Sol fallback, instead of Claude Sonnet 5.5 + OpenAI | Claude is not deployed on the Foundry resource. GPT-6.1 Sol is the architecture's own second provider, at the same price. Foundry rejects tools for GPT-6.x on Chat Completions (verified), hence the Responses API. | One vendor and one resource: no provider diversity. Local fallback mitigates outages. |
| ADR-8 | One process instead of 12 services; SQLite instead of PostgreSQL; an in-memory vault instead of Valkey + OpenBao | Course scope; the brief rewards a reliable simple system. Each service maps to one module with the same contract. | No process isolation or mTLS; single host |
| ADR-9 | Python policy engine over versioned JSON instead of OPA | Same deterministic, metadata-only semantics | No Rego, no signed bundle |
| ADR-10 | Own detector union instead of Presidio orchestration | Five recognisers did not need a registry framework | OpenMed-PII-Arabic not integrated |
| ADR-12 | Guard rescan sees tokens in place, threshold 0.5 | Measured: blanking tokens produced false hits on 96/96 items | 94/96 injected misses caught (vs 96/96 at 0.4) |
| ADR-13 | Hermes v0.14 (installed) instead of v0.22.5; session id on `base_url` | v0.14 has no `session_affinity_header` | No-bypass relies on config, not the firewall |
| ADR-17 | Every attachment becomes text locally (document service, local vision, LibreOffice, Whisper); pixels never leave. Hermes reads local files through an MCP tool rather than a terminal | One mechanism masks every modality; no network-capable tool | No pixel-level redaction; Arabic OCR of small text is imperfect |
| ADR-16 | Portal rebuilt on the AIN Assistant UI/UX (new code, AIN design tokens) over the Hermes API server; Hermes's own web UI kept as an alternative (`make hermes-ui`) | The user's direction; AIN's code is coupled to a production backend, so only the design is reused | No login (localhost only) |
| ADR-18 | The classifier sees the conversation, not the agent's system prompt (which is always masked) | Hermes's system prompt pushed a public question to Secret | Agent-injected memory does not set the level |
| ADR-20 | Output files come from Hermes's own file tools (no custom exporter) | "Hermes already produces outputs" | Office formats would need code execution, which stays off |
| ADR-21 | The model's reasoning summary is requested, restored locally, streamed to Hermes and shown in the portal with Hermes's live tool steps; kept in memory only, never audited | "Hermes has it, why is it hidden" | 2–4 s later first token when the model reasons; a summary, not the raw chain of thought |
| ADR-22 | The model's own turns go back as it wrote them: no rank tags, computed values shown as its `<calc:>` formula | An agent turn rewrote its file until the tool limit | A few more tokens per turn |

## 2.3 Missing features and their impact

- **Pixel-level image redaction** (EgoBlur, OWLv2). Images are described, never sent; the cloud reasons from the description.
- **ClamAV scanning and a gVisor sandbox** for attachments (limits on size, pages, members, zip bombs and XML entities are enforced in code).
- **Keycloak/OIDC, per-user Hermes runtimes.** The portal is single-user, on localhost.
- **Observability stack.** Per-request traces exist in the audit DB, but there are no dashboards or alerts.
- **CI/CD, signed releases, canary.** Tests are run manually.
- **Admission control.**
- **Strict-profile generalisation** (date → month) and **the Secret residual-risk check.**
- **The 1,000-request frozen evaluation set.** The synthetic 96-item set and a held-out seed stand in.

# 3. System architecture

![Implemented components and trust boundary](diagrams/components.png)

How a request flows:
- The user chats in the portal, or uses the Hermes CLI.
- The portal relays the conversation to Hermes's API server.
- Hermes, configured with the gateway as its only provider, sends every model call to `POST /v1/chat/completions` on the gateway.
- Inside the gateway, each call goes through the state machine below.
- Only the egress module talks to Azure Foundry, and only with the masked payload.
- The local lane (Core42) receives plaintext: the turn's new content for classification, or the whole conversation for a local-only answer.

![Request state machine](diagrams/state-machine.png)

| Component | Responsibility | Key interface |
|---|---|---|
| `app.py` | HTTP endpoint, SSE, auth, session id, receipts | OpenAI Chat Completions (I4) |
| `gateway.py` | State machine, guard loop, kill switch, tool authorisation, lanes | `prepare()` → `execute()` |
| `sanitizer/` | Segmentation, detection, classification, masking | `sanitize(messages, vault)` → `SanitizeResult` |
| `local_model.py` | Core42: assess (level + spans + confidence), answer | Azure deployments API (I6) |
| `guard.py` | Vault match + rescan without vault access | `scan(texts, vault, level)` |
| `egress.py` | Foundry: Responses and Chat transports, retries, fallback | normalised event stream (I7) |
| `vault.py` | Per-session AES-256-GCM, HMAC index, TTL | `token_for`, `reveal` (I8) |
| `restore.py` | Tolerant restore, `<calc:>`, streaming restorer | `StreamRestorer.feed/flush` |
| `policy.py` | Levels → decisions, floors, labels, tools, kill switch | `config/policy.json` |
| `audit.py` | Content-free checkpoints, egress records, hash chain | SQLite |
| `portal/` | Chat page + privacy receipt (BFF holds the keys) | I1, I3 |

# 4. Implementation details

**Technologies.**
- Python 3.12, FastAPI/uvicorn, httpx (async streaming), `cryptography` (AES-GCM), GLiNER 0.2.29 on CPU, SQLite, Hypothesis and respx for tests.
- Hermes Agent v0.14 as the agent harness.
- Docker for deployment.
- Dependencies are pinned in `requirements.lock`.

**Detection.**
- Rules run on an offset-preserving fold of the text. Arabic-Indic digits and Arabic letter variants map to canonical forms, so offsets stay valid in the original.
- Emirates IDs (Luhn) and AE IBANs (mod-97) are validated. A failed checksum lowers the score but still masks: recall first.
- A base64 probe catches identifiers smuggled through encoding.
- The Arabic head-noun rule closes EXP-1's miss on company names built from common words. It is skipped after determiners (section 5.3).
- All detectors' spans are merged, the longest span winning and then the more deterministic source.
- Every value found anywhere in the request, or already in the session vault, is masked in every message. NER is context-dependent; the load test showed why this matters.

**Classification.**
- One strict JSON-schema call per turn to the local model returns the level and up to 12 residual spans.
- Confidence is the probability of the first token of the level value, read from log-probs. Below 0.8 the level is raised by one.
- Labels and rule floors (e.g. an Emirates ID → Sensitive) can only raise the level, and a session's level never falls.

**Vault and tokens.**
- Each session has its own AES-256-GCM key.
- Every value is sealed with a fresh nonce and the session id as associated data, so a token copied from another session cannot be decrypted.
- Lookups use an HMAC of the normalised value, so there is no plaintext index.
- Tokens are deterministic per session. Re-masked history is therefore byte-identical across turns and retries, which keeps provider prompt caching effective.

**Rank tags.** Amounts and dates in the payload are ranked locally from their real values, e.g. "(lower amount)" or "(date rank 1 of 3, 1 = earliest)". EXP-1b showed this is the only hint form the model used every time.

**Egress guard.** Two independent stages:
1. **Vault match:** exact, normalised, digits-only and base64.
2. **Rescan:** rules, dictionaries and GLiNER, with no vault access.

A hit with known offsets is re-masked everywhere once. A hit that can't be located, or a second hit, sends the turn to the local lane. Two high-severity hits in an hour trip the kill switch.

**Restoration.**
- A tolerant parser accepts `[PERSON 1]` or bare `PERSON_1` and withholds unknown tokens.
- `<calc: …>` formulas are evaluated by an AST-restricted arithmetic evaluator.
- Tool-call arguments are restored per JSON string, so a value cannot break the JSON.
- The streaming restorer holds back only a possibly-unfinished token, formula or rank tag. A property test shows its output equals whole-text restoration for any chunking.

**Cloud transports.** One normalised event stream (`TextDelta`, `ToolCall`, `Finished`) over two transports: the Responses API for GPT-6.x and Chat Completions for GPT-5.6. Before the first token: two retries with jittered backoff, then the next route, then the local lane. Nothing is retried after the first token.

**Key engineering decisions** are in section 2.2; the full record is in `docs/DECISIONS.md`.

# 5. Testing and evaluation

## 5.1 Methodology

| Category | What | Count / result |
|---|---|---|
| Unit | Rules, checksums, folding, vault crypto/TTL, rank tags, parsers, policy, labels, segmentation, audit chain, egress transports (mocked HTTP) | part of 216 offline |
| Integration | Full HTTP turn in-process, with scripted fakes for Core42/Foundry so every branch is deterministic | part of 216 |
| Property | Streaming restore equals whole-text restore for 400 random chunkings | passes |
| Negative / failure | Classifier down or invalid, NER down, local model down → 503, provider 429/5xx/400/network, mid-stream failure, kill switch, guard leaks, images, tool limit, input cap, bad auth/session/messages/tools | part of 157 |
| Live | Real GLiNER + Core42 + Foundry | 3 / 3 |
| End to end | HTTP smoke (EN streamed, AR); real Hermes CLI; portal in a browser | pass |
| Quantitative | 96-item set, held-out seed, concurrency 8, sustained load | below |

## 5.2 Results

| Metric | EXP-1 set | Held-out seed |
|---|---|---|
| Gold spans leaked in the payload that left | 0 / 840 | 0 / 829 |
| Tokens restored exactly; withheld | 322 / 322; 0 | 324 / 324; 0 |
| Answers containing all expected values | 100% (baseline 100%) | 100% (baseline 100%) |
| Strict "which offer is lower" | 24 / 24 | 24 / 24 |
| End-to-end p50 / p95 | 2.4 / 3.2 s | 2.4 / 3.7 s |
| Local stages p95; cloud TTFT p95 | 0.92 s; 2.1 s | 1.17 s; 2.2 s |
| Cost per cloud request | US$0.00062 | US$0.00063 |

Throughput was 1.58 req/s at concurrency 4 and 2.93 req/s at concurrency 8, with p95 3.3 s.

**Attachments (FR2):** 48 memos × 6 formats (Word, PowerPoint, Excel, text PDF, scanned PDF, image) through the real pipeline:
- **Leaks:** none of the 2,464 sensitive values in cloud-bound payloads left.
- **Extraction recall:** 100% for Office files and English PDFs and images. For Arabic it was 72–86% on rendered or scanned pages, because the local vision model misreads small Arabic text; that costs answer quality, not privacy.
- **Read time:** under 10 ms for Office files and about 2.5–3 s for images and scans.

**Sustained load (NFR4):** 20 concurrent sessions, multi-turn (up to four turns, history resent each turn), 1 req/s aggregate for 30 minutes. Result: 1818 of 1818 requests completed, 60 in every full minute (1.0 req/s; 0.00% errors); end-to-end p95 4.0 s and p99 5.1 s; 2 turns answered locally; gateway peak memory 1919.2 MB. NFR4 is met for this configuration.

![The portal: restored answer (left) and what the cloud model saw (right)](images/portal-en.jpg)

## 5.3 Failures found, and what changed

The evaluation found defects. Each was fixed with a regression test:

| Found by | Defect | Fix |
|---|---|---|
| 8-item pilot | The guard's NER rescan on token-blanked text flagged role titles on every item, so every turn went local | Tokens kept in place, threshold 0.5. Calibrated: 0/96 false hits, 94/96 injected misses caught. |
| Run 1 | The Arabic head-noun rule masked the *question* ("أي شركة…" → "أي [ORG_3]"). Arabic strict comparison was 5/12. | Determiner exception → 12/12 |
| Run 1 | A guard re-mask covered one occurrence only, which could count toward the kill switch | Re-mask every occurrence |
| Load-test pilot | NER found a name in one message but not another, so the guard caught the leftover. Two such catches tripped the kill switch. | Values found anywhere in a request are masked everywhere. A 96-turn multi-turn replay then gave 0 severe hits. |
| Docker build | `sentencepiece`/`protobuf` missing from the lock; config path wrong inside the image | Pinned; `SH_CONFIG_DIR` plus a working-directory fallback |
| First smoke | The amount regex captured a trailing comma | Number pattern fixed |
| Portal use | A public question was rated Secret (system prompt in classifier input); ordinary words proposed as names; one session per Hermes runtime | ADR-18, span plausibility filter, per-conversation sessions |
| Attachment pilot | Arabic PDFs with a visual-order text layer extracted reversed | Read by the vision model |

## 5.4 Limitations of the evaluation

- The data comes from 8 templates. The held-out run changes values, not templates.
- Precision (over-masking) is not measured.
- "Correct" means every expected value appears in the answer; no human judged quality.
- One Arabic answer turned an apposition ("name, director") into "name *and* director". The optional local rewrite pass is not built.
- Latency was measured from a laptop over the internet to two clouds.

# 6. Deployment

**Environment.**
- macOS or Linux, Python 3.12.
- About 2 GB for the GLiNER weights; CPU is enough.
- A Core42 key with `gpt-4o` and `gpt-5.1`.
- An Azure Foundry resource with `gpt-6.1-sol` and `gpt-5.6-sol`.
- Optionally Hermes Agent and Docker.

**Configuration.**
- Secrets go in `.env` (template `.env.example`; never committed).
- Behaviour lives in `config/`: policy with hot-reloaded kill switch, model routes, dictionaries, allowlist.

**Execution.**

| Command | What it does |
|---|---|
| `make setup` | Creates the venv and installs the pinned dependencies |
| `make up` | Starts the gateway, Hermes API server and portal; open http://127.0.0.1:8080 |
| `make run` + `make hermes-chat` | Gateway plus an interactive Hermes terminal |
| `make docker` | The containerised gateway: offline model, non-root, read-only file system |
| `make test`, `make test-live`, `make eval`, `make load` | Offline tests, live tests, evaluation, load test |

# 7. AI-assisted development

**Tool.** Claude Code (Anthropic, Claude Opus 5.5) was used to read the architecture and experiment code, probe the provider APIs, and write the gateway, tests, scripts, Docker files and documentation. The team set the direction: Core42 for the local lane, Azure Foundry for the cloud lane, reuse of the Hermes harness. The team also reviewed the decisions.

**How generated code was validated.**
- API behaviour was probed live before design decisions were made. For example, GPT-6.x refusing tools on Chat Completions led to the Responses API.
- Tests were written for every module and failure path, including a property test.
- Generated code was evaluated against the unmasked baseline on real models.
- Every defect found (section 5.3) got a regression test.
- Several test-side errors, such as a hand-written ID with a wrong check digit, were fixed in the tests, not the code.

See `docs/AI_USAGE.md`.

# 8. Limitations and future improvements

1. **Replace Core42 with an on-prem model** (vLLM + Qwen3.5-9B) to restore the "content never leaves" property for the local lane. Re-run G3/G6.
2. **Provider diversity:** add Claude, directly or via Foundry when deployed, as a second vendor.
3. **Document and image pipeline** (sh-docs, OCR, EgoBlur/OWLv2) for FR2.
4. **Egress firewall and service split** (sh-egress in its own network namespace with the only provider credentials) for FR5 and defence in depth.
5. **Frozen evaluation set** (1,000 real-shaped requests, two blind reviewers) and precision measurement.
6. **Production portal:** OIDC and per-user Hermes runtimes; or integrate the gateway as a model provider inside the AIN platform itself.
8. **Arabic OCR quality:** a dedicated Arabic OCR model (e.g. PP-OCRv5 Arabic as in the architecture) for small scanned text.
7. **Observability and CI** (OTel traces, Prometheus alerts from §K, GitLab CI with the G1–G8 gates).

# 9. Individual contributions

*To be completed by the team: who did what, with evidence (commits, files, experiments). See `docs/AI_USAGE.md`, section 1.*
