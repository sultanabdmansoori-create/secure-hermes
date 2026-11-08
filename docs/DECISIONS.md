# Implementation decisions and traceability

This file records every place where the implementation differs from *Mask Locally, Reason
Globally: Secure Hermes Production Architecture* (25 Oct 2026), why, and what it costs. ADR-1 to
ADR-5 are the architecture's own decisions and are kept. ADR-6 onward were made during
implementation (8 Nov 2026).

## The two model decisions

| | Architecture | Implemented | Status |
|---|---|---|---|
| **Local lane** (classify, residual spans, local-only answers) | Qwen3.5-9B FP8 on vLLM 0.32, on-prem L40S | **Core42** (G42 sovereign cloud, UAE): `gpt-4o` classifies and finds spans; `gpt-5.1` writes local-only answers | **Changed:** stand-in (ADR-6) |
| **Cloud lane** (reasoning over masked text) | Claude Sonnet 5.5 (Anthropic API), GPT-6.1 Sol (OpenAI API) as second provider | **Azure AI Foundry**: `gpt-6.1-sol` (Responses API) primary, `gpt-5.6-sol` (Chat Completions) secondary | **Changed:** stand-in (ADR-7) |

### ADR-6 Local lane runs on Core42, not on-prem vLLM

- **Decision.** The "local" model is Core42.
  - `gpt-4o` makes the one schema call per turn: level plus residual spans, temperature 0, `json_schema` strict, confidence from token log-probs.
  - `gpt-5.1` answers local-only turns.
  - Credentials come from the Researcher project's Core42 resource. They are copied into `.env`, which is never committed.
- **Why.**
  - There is no GPU host for this deliverable.
  - Core42 runs inside the UAE, so data stays in-country.
  - Probed on 2026-11-08, it supports everything the design needs: strict JSON schema with log-probs (0.7 s), tool calling and streaming.
- **What it costs, stated plainly.** The architecture's local lane never sees the internet. Core42 is a third-party cloud, so **in this build, plaintext of every masked or local-only turn is processed by Core42.**
  - The trust boundary is "organisation + Core42", not "organisation".
  - That is acceptable for this deliverable because every test and demo uses synthetic data.
  - It is **not** acceptable for real Sensitive or Secret data without the data owner's approval.
- **What is unchanged.**
  - The local lane still only *proposes*: it can raise a level and add spans, never lower a level or approve egress.
  - Every failure of it fails closed (§K).
- **Swap path.** `secure_hermes/local_model.py` is the only file that knows the endpoint.
  - vLLM speaks the same Chat Completions body at `/v1/chat/completions` with a bearer key instead of the Azure deployments path with `api-key`.
  - The change is the URL builder and header (about 10 lines), plus a re-run of gates G3 and G6.

### ADR-7 Cloud lane runs on Azure AI Foundry, not the Anthropic and OpenAI APIs

- **Decision.** Two routes on the organisation's Foundry resource:
  1. `gpt-6.1-sol` with reasoning effort `low`, over the **Responses API**.
  2. `gpt-5.6-sol` over **Chat Completions**, as the fallback.
- **Why.**
  - Claude is not deployed on the Foundry resource. The `/anthropic/v1/messages` route returned 401 on 2026-11-08.
  - GPT-6.1 Sol is already the architecture's second provider. It is priced like Sonnet 5.5 (US$2 / US$10 per million tokens), so the cost model (§I) holds.
  - The Responses API is used because Foundry rejects function tools for GPT-6.x on Chat Completions. Measured: HTTP 400 "Function tools with reasoning_effort are not supported", and `reasoning_effort: none` is also refused.
  - GPT-5.6 Sol accepts tools on Chat Completions (verified), so the fallback route exercises the second transport.
- **What it costs.**
  - Both routes sit on **one Azure resource and one vendor**, so the provider diversity of §K ("then the second provider") is lost.
  - A resource-level outage takes both routes down. The gateway then answers locally, so the turn degrades instead of failing.
  - Foundry's content filter can reject a prompt (HTTP 400). That is surfaced as an explicit error and not retried.
- **What is unchanged.**
  - Only masked text leaves.
  - The provider key is used only by `egress.py`.
  - The 40-token surrogate contract (§C) is the byte-stable first system message.

## Structural changes

| ADR | Change | Why | Trade-off accepted |
|---|---|---|---|
| **ADR-8** One process | sh-gateway, sh-sanitizer, sh-egress, sh-vault and the restorer are **modules of one FastAPI process**. Each architecture service maps to one class with the same contract (table below). Valkey + OpenBao → in-memory `SessionVault`; PostgreSQL → SQLite with the same tables. | Course scope, one laptop. The brief rewards a simple, well-tested system over many services. The seams are kept, so splitting later is a deployment change. | No process isolation between the code that holds provider keys and the rest. No mTLS, no replicas. Vault and audit live on one host. Vault loss on restart is the architecture's own behaviour ("answers withheld, user re-submits"). |
| **ADR-9** Policy engine | OPA sidecar → `policy.py` reading versioned `config/policy.json`, hot-reloaded on change | Same semantics (deterministic, metadata only, Git-reviewed) with one fewer runtime | No Rego and no signed bundle; review relies on Git |
| **ADR-10** Detector orchestration | Presidio → a small detector union: UAE rules with Luhn/mod-97, dictionaries, GLiNER `gliner_multi_pii-v1`, an Arabic head-noun rule and the local model's residual spans | Presidio's registry adds an abstraction over five recognisers. GLiNER, the model EXP-1 measured, is used directly. | OpenMed-PII-Arabic and CAMeL normalisation are not integrated. The Arabic head-noun rule (EXP-1's fix for "تقنيات الرمال والبحر") partly covers the gap. That rule is skipped after a determiner ("أي شركة" = "which company"); the evaluation showed it otherwise masked the question itself. |
| **ADR-11** Classifier scope | The merged level + spans call runs on every turn's new content, labelled or not. Its spans are used at every masked level, not only Sensitive and Secret. | The merged call (§G) makes the spans free, and recall is the release gate | Adds a few false positives on Confidential turns |
| **ADR-12** Guard rescan | The egress-side GLiNER rescan sees tokens **in place** (not blanked), ignores spans that overlap tokens, and uses threshold **0.5** (detection uses 0.4). It runs only at Confidential and above. Open turns are rescanned with rules and dictionaries only. | Measured on the 96 EXP-1 items (`results/guard-calibration/`). With tokens blanked, GLiNER flagged role titles such as "Director of Procurement" on **96/96** items, so every turn went local. With tokens kept: 0.4 → 12/96 false-positive items, 0.5 → **0/96**. Injected misses caught: 0.4 → 96/96, 0.5 → **94/96**. On Open turns, NER would mask every public name. | The rescan misses 2/96 injected Arabic misses at 0.5. The first-line detector, the vault match and the evaluation's payload check (G2) still apply. |
| **ADR-13** Hermes pinning | Hermes **v0.14.0** is installed, not v0.22.5. It has no `session_affinity_header` and no managed config layer. The runtime id rides on `base_url` as `?sh_session=…`, which Hermes keeps on every call, auxiliary calls included. The gateway derives one session per conversation under it, from a hash of the conversation's first user message. Without this, one Secret chat kept every later chat of that runtime local. A call without that message gets its own session, and a new session is always classified on its full content. No-bypass relies on `fallback_providers: []` and on removing every other provider key from Hermes' environment. | Works with the Hermes actually installed, without patching it | Without the architecture's egress firewall, a Hermes misconfiguration could still reach another provider. Production needs the firewall (FR5). |
| **ADR-14** Images | Any turn with an image goes to the **local-only** lane | Image redaction (§D step 4: OCR, EgoBlur, OWLv2) is not built, so pixels must not leave | Image turns get the local model's quality |
| **ADR-15** Session level | A session's level only rises, and later turns are classified on their new content only | Each turn need not re-classify the whole history, and a Secret session cannot drift down | Once a session reaches Secret, the rest of it stays local |
| **ADR-16** Portal | A minimal portal is built: a FastAPI backend-for-frontend plus one static page (`secure_hermes/portal/`). Browser → portal → **Hermes API server** (Hermes's own OpenAI-compatible server, :8642) → gateway, as in architecture §B (I1, I3). It shows a per-turn *privacy receipt*: level, lane, masked span counts and cost from the content-free audit, plus the masked text that left, which the gateway holds in memory with the vault and never on disk. **Not chosen: reusing the AIN Agentic Platform's Assistant UI.** That UI is a 16,000-line `researcher.js` coupled to the AIN backend (PostgreSQL, Langflow, MCP servers, many services). | The architecture's React SPA + Keycloak portal was out of scope. Reusing AIN would make the deliverable unreproducible for graders and would couple it to a production system. A 300-line page exercises the same path. Plugging the gateway into AIN as a model provider is a future step. | No login (bound to 127.0.0.1), no uploads, no draft review. One Hermes runtime per `make up` rather than one per user. Each conversation still gets its own gateway session (ADR-13), but two chats that start with the identical message share one. |

### Architecture service → implementation module

| Architecture component | Module | Interface kept |
|---|---|---|
| sh-gateway (state machine, I4) | `secure_hermes/gateway.py`, `app.py` | OpenAI Chat Completions, SSE, OpenAI-style errors (403/409/413/422/503) |
| sh-sanitizer (I5) | `secure_hermes/sanitizer/` | `sanitize(messages, vault) -> SanitizeResult` with `sh.sanitize/1` fields: level, level_source, profile, decision, span counts |
| vLLM (I6) | `secure_hermes/local_model.py` | Chat Completions + `response_format: json_schema` (ADR-6) |
| ner-svc | `secure_hermes/sanitizer/ner.py` | text → spans, or `DetectorUnavailable`, which fails closed |
| sh-vault (I8) | `secure_hermes/vault.py` | per-session AES-256-GCM, session id as associated data, same value → same token, 24 h TTL |
| sh-egress (I7) | `secure_hermes/egress.py` + `guard.py` | stream with retries before the first token and route fallback; guard rescan without vault access |
| Restorer (§D step 8) | `secure_hermes/restore.py` | tolerant parser, `[withheld]`, `<calc:>`, streaming-safe |
| PostgreSQL (§H) | `secure_hermes/audit.py` (SQLite) | `request`, `request_state`, `span_stat`, `egress_record`, hash-chained `audit_event` |
| OPA | `secure_hermes/policy.py` + `config/policy.json` | allow / mask / local-only / block; tool allow-list per level; kill switch |

## Proposal-to-implementation traceability matrix

Status key:
- **Done**: implemented and tested.
- **Partial**: the core is implemented, but some parts are missing.
- **Changed**: implemented differently, with a reason.
- **Simulated**: a stand-in is used and named as one.
- **Not built**: absent.

Evidence: test files are under `tests/`; measured numbers are in `docs/EVALUATION.md`.

| Requirement / component | Status | Evidence |
|---|---|---|
| FR1 Mask when label or classifier says Confidential+ | **Done** | Labels from explicit markings and `[[SH-LABEL:…]]`. Classifier with log-prob confidence; < 0.8 raises one level. Rule floors (Emirates ID → Sensitive). `test_labels_and_tools`, `test_rule_floor_overrides_an_open_classification`, `test_low_confidence_raises_one_level`, `test_secret_label_stays_local`. *Office/PDF metadata labels need sh-docs: not built.* |
| FR2 Mask text, PDF, DOCX, PPTX, XLSX and images | **Partial** | Text in every message, tool result and tool-call argument: **done**. Documents, OCR and image redaction: **not built**; images go local-only (ADR-14). |
| FR3 Exact restore; unknown or foreign tokens withheld | **Done** | `test_restore.py`: exact and repaired tokens, `[withheld]`, cross-session, a streaming property test (400 random chunkings), `<calc:>`, JSON-safe tool arguments. Live: **322/322** tokens exact. |
| FR4 Fail closed on low confidence, parser failure or outage | **Done** | `test_classifier_failure_fails_closed` (unavailable / invalid JSON), `test_ner_outage_fails_closed`, `test_local_model_down_blocks_with_explicit_error`, sanitize timeout → local. |
| FR5 Every Hermes call passes the gateway | **Partial** | Real Hermes v0.14 (CLI and API server) pinned by config (ADR-13): `make hermes-demo`, `make hermes-chat`, `make up`. The egress firewall is not built. |
| NFR1 Privacy: 0 high-severity disclosures | **Met on the synthetic set** | **0/840** and **0/829** (held-out) gold spans in the payload that left. The 1,000-request frozen set has not been built (EVALUATION.md §2–3). |
| NFR2 Utility ≥ 90% of unmasked | **Met on the synthetic set** | Utility ratio **1.00** (100% vs 100%, strict comparison 24/24). Run 1 scored 0.958 before the Arabic head-noun fix. |
| NFR3 Latency p95 ≤ 20 s | **Met (single-turn)** | End-to-end p95 **3.2 s**, local stages p95 **0.92 s**, cloud TTFT p95 **2.1 s**. |
| NFR4 Capacity: 20 sessions, 1 req/s | **Met** | 20 multi-turn sessions for 30 min: **1.0 req/s** sustained for 30 min, 0.00% errors, p95 4.0 s (`results/load-2026-11-08-nfr4/`). |
| NFR5 Availability ≥ 99% | **Not measured** | Pilot SLO; `/healthz` and `/readyz` exist. |
| NFR6 Cost < US$0.08 per request | **Met (cloud lane)** | **US$0.0006** per request (Core42 not priced). |
| NFR7 Retention: vault ≤ 24 h, audit 30 days | **Done** | `VaultStore` TTL purge, `AuditStore.purge`, purge loop every 10 min; `test_vault_store_ttl_purge`, `test_audit_rejects_unknown_fields_and_purges`. |
| NFR8 Productivity vs manual redaction | **Not measured** | Needs the pilot user study. |
| ADR-1 Gateway is Hermes's only provider | **Done** | OpenAI-compatible endpoint; tokens split across stream chunks and inside tool-call arguments are restored. |
| ADR-2 Typed tokens + local rank tags | **Done** | `masking.py`; `test_rank_tags_*`; tags appear in the outbound payload (`test_confidential_turn_masks_everything_and_restores`). |
| ADR-3 Label, then classifier | **Done** | See ADR-11 for scope. |
| ADR-4 Local model | **Simulated** | Core42 (ADR-6). |
| ADR-5 Graded level profiles | **Partial** | Open → guarded egress; Confidential/Sensitive → masked egress; Secret → local unless the data owner approves the task type. *Strict-profile generalisation (date → month) and the Secret residual-risk check are not built.* |
| Egress guard (§D step 6) | **Done** | Vault match (exact, normalised, digits-only, base64) + rescan; re-mask once, then local; kill switch after 2 severe hits in an hour. `test_guard_*`. |
| Request state machine + checkpoints (§F) | **Done** | `gateway.py`; states asserted in `test_confidential_turn_masks_everything_and_restores`. *Resume-from-checkpoint after a crash is not built* (a crashed turn fails and Hermes retries). |
| Tool authorisation per level (§F) | **Done** | `test_tool_call_arguments_are_restored_and_policy_checked`, `test_disallowed_tool_proposal_is_refused`, 8-iteration limit. |
| Content-free audit, hash chain (§H) | **Done** | `test_audit_chain_detects_tampering`, `test_audit_schema_has_no_content_columns`. |
| Provider retries and fallback (§K) | **Done** | `test_egress.py` (retry on 429, no retry on 400, route fallback, network errors); local fallback in `test_provider_failure_before_first_token_falls_back_local`. |
| Kill switch (§J) | **Done** | `egress_enabled=false` in policy (hot reload); automatic trip in the gateway. `test_kill_switch_keeps_confidential_local`. |
| Encoded secrets (§K) | **Done** | NFKC, Arabic-Indic digit folding, a base64 probe in detection and in the guard. `test_base64_smuggled_identifier_is_detected`. |
| sh-docs, MinIO, ClamAV, OCR | **Not built** | Out of scope for this deliverable; impact: attachments cannot be used. |
| sh-portal | **Partial** | Chat + privacy receipt over the Hermes API server (ADR-16); `tests/test_portal.py`; screenshots in `docs/images/`. |
| Keycloak/OIDC login | **Not built** | Portal bound to 127.0.0.1; gateway keys are bearer tokens. |
| Observability stack (OTel, Prometheus, Grafana) | **Not built** | Content-free logs and the audit DB provide traces per request id. |
| Container deployment (§I) | **Done (single service)** | `Dockerfile` (deps layer, GLiNER baked in, offline, non-root, read-only root fs) + `docker-compose.yml`; built and smoke-tested on 2026-11-08 (EVALUATION.md). |
| CI/CD, cosign, canary (§J) | **Not built** | Pinned `requirements.lock`; tests run with `make test`. |
| Admission control (§G) | **Not built** | No per-user rate limit or queue. |
