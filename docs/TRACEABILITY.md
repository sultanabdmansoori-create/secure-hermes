# Proposal-to-implementation traceability matrix

Every requirement, decision, component, interface and operational commitment in *Mask Locally,
Reason Globally: Secure Hermes Production Architecture* (25 Oct 2026, the submitted architecture
document) is traced here to what this repository implements, with evidence. Section references
(§A–§L) are to that document. ADR-6 onward are implementation decisions, recorded with their
reasons in [DECISIONS.md](DECISIONS.md). Measured numbers live in one place,
[EVALUATION.md](EVALUATION.md); this file points to them.

**Status words.**

| Status | Meaning |
|---|---|
| **Completed** | Built as specified (or by an equivalent mechanism named in the row) and covered by tests or measurements |
| **Partial** | The core is built and tested; the parts named in the row are missing |
| **Modified** | Built differently from the architecture, by a recorded decision; the row says why and what it costs |
| **Simulated** | A stand-in service replaces the specified one. It is named as a stand-in in the code, the UI and the docs, never presented as the real component |
| **Not implemented** | Absent from this build; the row states the impact |

**Summary.** Of the 5 functional requirements, 2 are Completed and 3 Partial (FR1 recall target
not shown at the stated scale, FR2 image pixel redaction, FR5 network-level enforcement). Of the
8 non-functional requirements, NFR3 is met on one host and NFR4 by a 30-minute load test; NFR1
and NFR2 are Partial (measured on synthetic sets smaller than the 1,000-request set, without
blind reviewers), as are NFR6 and NFR7; NFR5 and NFR8 need the pilot and are Not implemented.
Both model services are Simulated by managed endpoints (ADR-6, ADR-7), and an offline mode
added for evaluators simulates both with deterministic stand-ins (ADR-30). The twelve-service
topology is Modified into one process plus Hermes and the portal (ADR-8). Since 7 December
the build serves several users through Open WebUI with local accounts (ADR-32), answers Sovereign
turns on the device (ADR-33), and has admission control, Prometheus metrics and a SIEM export of
the audit chain (ADR-34). Still Not implemented from the operations stack: SSO through Keycloak,
OpenBao, dashboards and tracing, MLflow/DVC release gates and canary; a CI workflow runs lint and
the offline tests.

Across the 97 rows below: **29 Completed, 27 Modified, 25 Partial, 4 Simulated,
12 Not implemented.**

## 1. Requirements (§A)

| ID | Requirement and target | Status | Implementation and evidence | Deviation and impact |
|---|---|---|---|---|
| FR1 | Mask when the document label or the context classifier says Confidential+; labels from Office/PDF metadata; classifier recall ≥ 99% on Confidential+ | **Partial** | Labels: Microsoft Purview/MSIP keys in DOCX/XLSX/PPTX (`docProps/custom.xml`, `LabelInfo.xml`) and PDF Info/XMP, plus header/footer markings (`attachments/labels.py`, `extract.py`); `test_attachments.py` (label tests). Classifier: one Core42 schema call with log-prob confidence (`local_model.py`); rule floors (Emirates ID → Sensitive). Low confidence escalates by direction (ADR-25). **Measured:** on the 48-item labelled level set (24 English, 24 Arabic), recall on Confidential+ 36/36, exact level 45/48, Secret 12/12 (EVALUATION §0, §7; `scripts/evaluate_levels.py`, `eval/levels.jsonl`). **Missing:** a set large enough to show ≥ 99%. With 36 Confidential+ items, 36/36 has a 95% lower bound of about 90%; showing 99% needs about 300 Confidential+ items with no miss. The 1,000-request frozen set is not built. | The level set is synthetic and author-labelled. On 10 November, 3 of the 12 Secret items stayed local only by failing closed after a content-filter refusal; on 12 November the classifier rated all 12 Secret. A classifier refusal (content filter) fails closed to the local lane, and the next turn is classified on the whole conversation (ADR-27). |
| FR2 | Mask text, PDF, DOCX, PPTX, XLSX and images (text, faces, logos, stamps, signatures); span recall ≥ 99% per language | **Partial** | Every attachment type becomes text locally and is masked like text (ADR-17): PDF (text + scans), Office (new and legacy), OpenDocument, RTF, e-mail, HTML/XML/JSON/CSV, archives, SQLite, Parquet, EPUB, images, audio, video. 56 tests in `test_attachments.py`; 288-file attachment evaluation (EVALUATION §2b); 22-format end-to-end check (EVALUATION §6). Text span recall: EXP-1 and the evaluation sets (EVALUATION §2). | **Image pixel redaction is not built** (EgoBlur, OWLv2, PaddleOCR boxes). Instead pixels never go to the cloud model: images are transcribed and described by the local lane and only masked text leaves (ADR-14, ADR-17). Visual elements raise the level (signature → Confidential, ID document → Sensitive). Arabic extraction from rendered images and scans is below target (EVALUATION §2b). The extractor reads hidden Word text, headers, hidden sheets and speaker notes (and masks them), but not Word comments, tracked changes, document properties, Excel cell comments, PDF metadata and annotations or image EXIF: those are neither masked nor sent (EVALUATION §6c). |
| FR3 | Restore exact values by code; withhold unknown or foreign tokens; 100% exact, 0 cross-session restores | **Completed** | `restore.py`: tolerant parser, `[withheld]`, `<calc:>` evaluated locally, streaming-safe (property test over random chunkings), tool-call arguments. Vault binds the session id as AES-GCM associated data. Sessions are scoped by client key (ADR-26): `test_another_runtime_cannot_read_or_restore_a_session_by_naming_it`. Exact restoration: EVALUATION §0. For a signed-in user, a token whose value only Hermes's system prompt holds (the server account's home folder) is restored as `[withheld]` (ADR-32, `test_a_signed_in_user_cannot_read_a_name_from_the_system_prompt`); scenario test 36/36 with cross-user probes (EVALUATION §6c). | — |
| FR4 | Fail closed on low confidence, parser failure or scanner outage; 0 unmasked egress | **Completed** | Classifier unavailable or invalid → local lane (`test_classifier_failure_fails_closed`); NER down → local (`test_ner_outage_fails_closed`); sanitize timeout or vault error → local; low confidence → raised level (ADR-25); guard hit → re-mask once, then local; unreadable attachment → refused with a message; local model down → explicit 503, nothing sent. After an unclassified turn the next one is classified on the whole conversation (ADR-27, `test_turn_the_classifier_could_not_judge_is_judged_with_the_next_one`). | ClamAV scanning is not built (see sh-docs). |
| FR5 | Every Hermes model call, main and auxiliary, passes the gateway; no direct provider route | **Partial** | Hermes's main model and all 11 auxiliary tasks (vision, compression, titles, session search, web extract, curator and others) are pinned to the gateway in `deploy/hermes/config.yaml` (ADR-13, ADR-24); `fallback_providers: []`; `scripts/up.sh` unsets every provider key in Hermes's environment. Checked end to end: the inline-image case of `scripts/e2e_artifacts.py` goes through Hermes's vision tool to the gateway. | **No egress firewall**: enforcement is configuration, not network. Hermes v0.14 has no managed (user-proof) config layer (ADR-13). Impact: a user who edits Hermes's config could route around the gateway on this laptop. |
| NFR1 | Privacy: 0 high-severity disclosures in 1,000 held-out requests | **Partial** | Egress guard (two stages) plus kill switch. **Measured:** 0 gold values in any cloud payload: 0/840 on the 96-item EXP-1 set, 0/840 and 0/840 on two held-out sets of 96, 0/2,736 on 288 attachment turns, 0 partial leaks, 0 leaks in the stress (12 + 36 + 36 turns), files-in-and-out (22 + 21 + 21 turns) and adversarial (64 attacks) runs (EVALUATION §0); 95% upper bound on the per-value leak rate about 0.06%. **Missing:** the 1,000 held-out requests. 192 held-out requests were measured, and they use the same 8 templates as the development set. | Synthetic, templated data only (EVALUATION §8). |
| NFR2 | Utility ≥ 90% of the unmasked baseline task score | **Partial** | **Measured:** utility ratio 1.00 against the unmasked baseline on three sets of 96 (288 requests): every expected value present in 100% of masked and 100% of baseline answers; strict "which offer is lower" 72/72 against 72/72 (EVALUATION §0, §2). **Missing:** the task score is automatic (every expected string present after restoration). The two blind reviewers on the 1,000-request frozen set are not used. | Fluency and reasoning quality are not judged. |
| NFR3 | Latency p95 ≤ 20 s end to end; cloud TTFT ≤ 5 s; local stages ≤ 6 s p95 | **Completed** (single host) | End-to-end, local-stage and TTFT percentiles: EVALUATION §0, §4. | Measured on one laptop against managed endpoints, not the L40S host. |
| NFR4 | 20 concurrent sessions; ≥ 1 completed request/s for 30 min | **Completed** | `scripts/loadtest.py` (`make load`), 20 multi-turn sessions for 30 minutes, EVALUATION §4. Admission control (ADR-34) does not throttle this load: 60 calls/min on one key is under the 120/min limit. | — |
| NFR5 | Availability ≥ 99% in the pilot; < 1% service errors | **Not implemented** | `/healthz`, `/readyz` (NER, local model, policy, kill switch); error rates from the load test (EVALUATION §4). | Needs a pilot and an SLO dashboard. |
| NFR6 | Cost < US$0.08 per successful request at 20,000/month | **Partial** | Cloud tokens and cost recorded per request in `egress_record`; per-request cloud cost in EVALUATION §0. | Only the cloud lane is priced. Core42 calls (classifier, vision, local answers) are not metered by the gateway, and the architecture's figure includes the GPU and CPU hosts (§I). |
| NFR7 | Retention: uploads and vault ≤ 24 h; content-free audit 30 days | **Partial** | Purge job every 10 minutes (`app.purge_once`): vaults 24 h after creation, `var/uploads` files after 24 h, request records after 30 days (audit events are kept so the hash chain stays verifiable), `var/workspace` files after 30 days unchanged (`retention.py`, `test_retention.py`, `test_vault_store_ttl_purge`, `test_audit_rejects_unknown_fields_and_purges`). Each purge round is audited. | Hermes's own session store (`state.db`, plaintext history) and the browser's saved chats (localStorage) are not purged by Secure Hermes. The architecture keeps Hermes history on an encrypted per-user volume; here it is one local folder. Open WebUI's chat history (`var/webui/webui.db`, plaintext) is kept until a user deletes the chat; the purge job does not touch it (ADR-32). |
| NFR8 | Productivity: median task time ≥ 30% below manual redaction | **Not implemented** | — | Needs the pilot user study. |

## 2. Architecture decisions (§A)

| ADR | Decision | Status | Evidence | Note |
|---|---|---|---|---|
| ADR-1 | The gateway is Hermes's only model provider (custom OpenAI-compatible endpoint) | **Completed** | `app.py` `/v1/chat/completions` (SSE and JSON); tokens split across stream chunks and inside tool arguments are restored (`test_restore.py`, `test_gateway.py`). Pin: see FR5. | Managed-config pin: see ADR-13. |
| ADR-2 | Typed tokens plus local rank tags | **Completed** | `masking.py`; `test_rank_tags_*`; tags only on user, system and tool text (ADR-22). | — |
| ADR-3 | Label first, then the local classifier; a label can only raise the level | **Completed** | `sanitizer/pipeline.py`; `test_labels_and_tools`, `test_rule_floor_overrides_an_open_classification`. | Low confidence: one level up only toward a level the classifier weighed (ADR-25). Classifier input excludes the agent's system prompt (ADR-18). |
| ADR-4 | One local Qwen3.5-9B FP8 on vLLM, plus encoder NER | **Simulated** | Core42 `gpt-4o` (classify, spans, vision) and `gpt-5.1` (local answers) stand in (ADR-6); GLiNER runs locally on CPU. Sovereign turns are answered by Qwen3.5-9B (4-bit GGUF) on llama.cpp on the device when it is running, with no external call (ADR-33). | Core42 receives plaintext: synthetic data only. Swap path in ADR-6. |
| ADR-5 | Graded level profiles; Secret local unless the data owner approves the task type | **Partial** | `policy.py` + `config/policy.json`: Open → guarded egress; Confidential/Sensitive → masked egress; Secret → local unless `secret_approved_task_types` names the task (empty). | Strict-profile generalisation (date → month, site → region) and the Secret residual-risk re-identification check are not built. |

## 3. Components (§B)

| Component | Architecture | Status | Implementation and evidence | Deviation and impact |
|---|---|---|---|---|
| sh-portal | React SPA + FastAPI BFF, OIDC via Keycloak, maps users to runtimes | **Modified** | **Open WebUI 0.13.5** on 127.0.0.1:8090 is the multi-user interface: accounts and admin/user roles, chats per user, Arabic RTL, the privacy receipt, reasoning and tool steps as status lines, attachments read locally through the portal, files the agent wrote, a Sovereign toggle (ADR-32; `secure_hermes/webui/`, `test_webui.py`, `test_webui_setup.py`; live: the `pipe-live`, `pipe-sovereign` and `pipe-attachment` scenarios and the browser check, EVALUATION §6c–6d). It calls the portal's service API (`secure_hermes/portal/`, FastAPI BFF), which scopes the gateway session, receipts, thinking and Library to the user and chat. The classic single-user page (chat, attachments, "How was this built?" trace, Library, Sovereign and Temporary modes; ADR-16, ADR-21; `test_portal.py`) stays on :8080. Keys never reach the browser. | Local accounts, not Keycloak SSO; one shared Hermes runtime with per-user folders instead of one runtime per user; loopback HTTP. |
| Hermes runtime | Hermes v0.22.5, one container per user, stopped after 30 min idle | **Modified** | Hermes v0.14.0 pinned by commit (`scripts/install_hermes.sh`), API server in an isolated `HERMES_HOME`, file tools in `var/workspace`; terminal, browser, web and code execution off (ADR-13, ADR-20). | One runtime shared by all signed-in users: each user's turns run in their own gateway session, and their file tools are confined to `users/<id>/` (ADR-32). No per-user containers or idle stop. |
| sh-gateway | FastAPI, OPA sidecar, 2 replicas, mTLS | **Modified** | `gateway.py` (state machine), `app.py` (HTTP), `sessions.py` (ADR-26); one process (ADR-8). | No replicas, no mTLS (loopback only). |
| sh-sanitizer | Presidio + UAE recognizers, 2 replicas, gRPC | **Modified** | `sanitizer/`: rules with Luhn and mod-97 checks, money columns and fields (ADR-24), dictionaries, GLiNER, Arabic head-noun and `<brand> لل<sector>` rules, local-model spans, plausibility filter (ADR-10). | No Presidio registry; in-process module. |
| sh-docs | Docling, PaddleOCR, Tesseract, ClamAV, gVisor sandbox, PostgreSQL job queue, MinIO | **Partial** | `attachments/` in-process (ADR-17): type sniffing, every format above, labels, limits (size, pages, members, zip bombs, XML entity expansion, macros never run), LibreOffice/ffmpeg/Whisper locally, Core42 vision with Tesseract fallback; `POST /v1/documents`; MCP reader for Hermes. | **Not built:** ClamAV, gVisor sandbox, async job queue, MinIO storage (nothing is stored; files are parsed in memory). Parsing runs in the gateway process, so a parser exploit would reach the process that holds the provider key. |
| vLLM (Qwen3.5-9B FP8) | On-prem L40S | **Simulated** | Core42 (ADR-6); for Sovereign turns, Qwen3.5-9B Q4_K_M on llama-server on 127.0.0.1 (`device_model.py`, `scripts/device_model.sh`, `test_device_model.py`; ADR-33). | See ADR-4. |
| ner-svc | GLiNER, OpenMed-PII-Arabic, EgoBlur, OWLv2 on GPU | **Partial** | GLiNER `gliner_multi_pii-v1` on CPU in-process (`sanitizer/ner.py`), loaded offline. | OpenMed-PII-Arabic, EgoBlur and OWLv2 not integrated (ADR-10, ADR-14). Arabic organisation names are covered by rules. |
| sh-vault | Valkey 8 in memory, AES-256-GCM, keys wrapped by OpenBao | **Modified** | `vault.py`: per-session AES-256-GCM, session id as associated data, HMAC lookup, same value → same token, 24 h TTL; in process memory. | No OpenBao; a gateway restart drops vaults, so pending answers show `[withheld]` (as the architecture specifies for a Valkey loss). |
| sh-egress | Provider SDKs behind an allowlisting forward proxy, 2 replicas | **Modified** | `egress.py` (Responses and Chat Completions transports, retries before the first token, route fallback) + `guard.py` (vault match and rescan without vault access). | Same process as the rest (ADR-8); no forward proxy (see FR5). |
| PostgreSQL 17 | Metadata, job queue, audit, policies | **Modified** | `audit.py`: SQLite with the same tables (`request`, `request_state`, `span_stat`, `egress_record`, hash-chained `audit_event`); `test_audit_chain_detects_tampering`, `test_audit_schema_has_no_content_columns`. | No replica, no point-in-time restore. |
| MinIO | Encrypted uploads, deleted within 24 h | **Modified** | Uploads are parsed in memory and never stored by the gateway; files a user drops in `var/uploads` for the agent are purged after 24 h (NFR7). | — |
| Observability | OTel, Prometheus, Grafana, Loki, Tempo, Alertmanager | **Partial** | `GET /metrics` (Prometheus text, content-free; ADR-34): requests by lane, level and decision; refusals; admission; guard hits; kill switch; in flight; latency histogram; cloud cost and tokens (`test_admission.py`). Content-free logs, per-request state and timings in the audit DB, the portal's trace view. | No OTel traces, Grafana, Loki, Tempo or Alertmanager rules are shipped. |
| SIEM | Content-free audit events sent over TLS to the organisation's SIEM (§A, Figure 1) | **Modified** | `GET /admin/audit/export` (operator key; NDJSON in chain order with each event's hash, and a `chain_ok` trailer) and `scripts/siem_export.py` (state file, at-least-once delivery, a chain-break line) for a log forwarder such as Fluent Bit or the Splunk Universal Forwarder (ADR-34; `test_admission.py`). Audit events stay in the local SQLite hash-chained table (`audit.py`; `test_audit_chain_detects_tampering`). | Pull and file rather than push: TLS transport to the SIEM is the forwarder's. |
| Keycloak / OIDC | Login, RBAC | **Partial** | Open WebUI accounts with admin and user roles; sign-up off, accounts created by the administrator; admins cannot open users' chats (ADR-32). Gateway keys per runtime; operator key for the kill-switch reset and audit export (ADR-26, ADR-34). | No SSO, MFA or Keycloak; passwords live in Open WebUI's database. |
| OpenBao | Secrets, key wrapping | **Not implemented** | Secrets in `.env` (git-ignored, excluded from Docker builds by `.dockerignore`). | — |
| Forward proxy / egress firewall | Only sh-egress reaches the two API hosts | **Not implemented** | — | See FR5. |

## 4. Interfaces (§C)

| Interface | Architecture | Status | Implementation |
|---|---|---|---|
| I1 Chat (browser → portal) | HTTPS + SSE, OIDC, CSRF, `turn_id` | **Modified** | Open WebUI (sign-in) → pipe → `POST /api/chat` with the service key, user and chat (SSE with inline thinking, receipts and files; ADR-32); the classic page uses the same route without a login; the browser's chat id names the gateway session (ADR-26). CSRF: cross-origin POSTs are refused (`Origin`, `Sec-Fetch-Site`) and every page carries a Content-Security-Policy (ADR-31, `test_security_headers_and_cross_origin_posts_are_refused`). No OIDC or HTTPS on loopback. |
| I2 Upload (portal → sh-docs) | `POST /v1/documents` → 202 + async job | **Modified** | `POST /v1/documents` synchronous (multipart, ≤ 10 files, more refused with `SH_DOC_TOO_MANY`, size limit), returns labelled text; nothing stored. The Hermes document reader (`secure_docs` MCP) uses the same interface with its runtime key (ADR-29). |
| I3 Agent (portal → Hermes) | Hermes API server, per-runtime key | **Completed** | Hermes API server on :8642 with its own key held by the portal backend. |
| I4 Model (Hermes → gateway) | OpenAI Chat Completions + SSE, mTLS + per-runtime bearer key, `X-SH-Session` | **Modified** | Bearer runtime key; session from `X-SH-Session`, `?sh_session=` or the `/s/<id>/v1` path (Hermes v0.14 has no affinity header: ADR-13, ADR-24); scoped by key and split per chat (ADR-26). No mTLS (loopback). Errors are OpenAI-style (`policy_block`, `SH_*` codes). |
| I5 Sanitize (gRPC) | `sh.sanitizer.v1` | **Modified** | In-process call `Sanitizer.sanitize(messages, vault)` returning the `sh.sanitize/1` fields (level, level_source, profile, decision, spans counts). |
| I6 Local model | OpenAI-compatible + `json_schema`, 6 s, 1 retry on invalid JSON | **Completed** | `local_model.py` (Azure deployments API at Core42): strict JSON schema, temperature 0, log-probs, one retry; every failure is a typed exception (`test_local_model.py`). |
| I7 Egress | gRPC to sh-egress, then HTTPS; connect 5 s, first token 10 s, total 45 s, 2 retries before the first token, then the second provider | **Modified** | In-process; Foundry Responses API, fallback route on Chat Completions; connect 5 s, first token **20 s** (GPT-6.1 reasoning at medium effort starts later), total 45 s; retries on 429/5xx before the first token (`test_egress.py`). One vendor, two routes (ADR-7). |
| I8 Vault | Valkey HSET with TTL | **Modified** | In-memory `VaultStore` with the same semantics (ADR-8). |
| Error payloads (§C) | OpenAI-style error with `type`, `code`, `retryable`, `request_id` | **Completed** | `GatewayError.body()`; `test_gateway.py` error cases (401, 400, 403, 413, 422, 503); 429 `SH_BUSY` / `SH_RATE_LIMITED` with Retry-After in `test_admission.py`. |

## 5. AI pipeline (§D)

| Step | Architecture | Status | Implementation |
|---|---|---|---|
| 1 Label | MSIP keys, PDF Info/XMP, header/footer markings | **Completed** | `attachments/labels.py`, `extract.py`; explicit `[[SH-LABEL:…]]` and text markings; unreadable label metadata is reported as a warning, not skipped silently. |
| 2 Classify | One schema call, log-prob confidence, < 0.8 → one level up, rule floors | **Modified** | As specified, plus direction-aware escalation (ADR-25) and conversation-only input (ADR-18); level set EVALUATION §7. |
| 3 Detect | Presidio union: UAE regexes, dictionaries, GLiNER 0.4, OpenMed-PII-Arabic, LLM pass | **Modified** | Union of rules, dictionaries, GLiNER 0.4, Arabic rules, Core42 spans at every masked level (ADR-11); plausibility filter on statistical spans. OpenMed-PII-Arabic not integrated. |
| 4 Images | PaddleOCR → boxes; EgoBlur; OWLv2; captions | **Modified** | Local-lane vision returns transcription, description and element flags; pixels never go to the cloud model (ADR-14, ADR-17). No pixel redaction. |
| 5 Mask | Session-consistent tokens, rank tags, strict-profile generalisation | **Partial** | Tokens and rank tags (`masking.py`, `vault.py`); echo memory for the model's own text (ADR-23). Generalisation of quasi-identifiers not built (ADR-5 row). |
| 6 Egress guard | Vault match + rescan without vault access; re-mask once → local | **Completed** | `guard.py`; ID digits matched within one number (ADR-24); kill switch after 2 severe hits per hour; `test_guard_*`. |
| 7 Reason | Claude Sonnet 5.5, effort medium, thinking off; GPT-6.1 Sol second provider | **Simulated** | Azure Foundry `gpt-6.1-sol` (Responses API, effort medium, reasoning summaries shown restored: ADR-21), fallback `gpt-5.6-sol` (ADR-7). |
| 8 Restore | Tolerant parser, `[withheld]`, `<calc:>`, optional Arabic agreement rewrite | **Partial** | All but the Arabic agreement rewrite pass, which is not built (restored Arabic names keep the model's grammar around the token). |

## 6. Parallelism (§E) and optimisation (§G)

| Item | Status | Note |
|---|---|---|
| GPU memory plan, data-parallel replicas, TP/PP/EP decisions (§E) | **Not implemented** | No GPU host in this build (ADR-6); the analysis stands for the on-prem deployment. |
| One merged level + spans call (§G) | **Completed** | `LocalModel.assess` (one call, ≤ 12 spans, compact JSON). |
| Document-first layout + prefix caching, FP8, continuous batching, priority scheduling (§G) | **Not implemented** | vLLM-side settings; Core42 is a managed endpoint. |
| LLM contextual pass only for Sensitive/Secret (§G) | **Modified** | Runs on every classified turn, because the merged call makes the spans free (ADR-11). |
| Admission control (≤ 32 in flight, 10/min/user, 429) (§G) | **Modified** | `admission.py` (ADR-34): ≤ 32 in flight, over it a wait of up to 10 s (`busy_wait_s`) for a slot, then 429 `SH_BUSY`; 120 model calls per 60 s per principal = key + signed-in user (429 `SH_RATE_LIMITED`), Retry-After, audited, hot-reloaded; `test_admission.py`. The per-user limit counts model calls, not turns (an agent turn makes up to 9); per process, not shared across replicas. |
| Provider prompt caching via byte-stable prompts (§G) | **Partial** | The surrogate contract is the byte-stable first system message and tokens are session-stable; caching is the provider's (not measured). |

## 7. Agent harness and orchestration (§F)

| Item | Status | Implementation and note |
|---|---|---|
| Deterministic state machine; no model authorises egress | **Completed** | `gateway.py`; states in the audit (`request_state`); diagram in ARCHITECTURE.md. |
| Checkpoints with state + audit in one transaction | **Completed** | `AuditStore.checkpoint`. |
| Resume from checkpoint after a crash | **Not implemented** | A crashed turn fails and Hermes retries it. |
| Retries: local once, provider twice before the first token | **Completed** | `local_model.py`, `egress.py`. |
| Timeouts: local 4 s, sanitize 8 s, egress 45 s, turn 60 s | **Modified** | Local 6 s (Core42 over the internet), sanitize 8 s, first token 20 s, egress 45 s, local answer 45 s (`config.py`). There is no separate whole-turn timer: sanitize plus egress bound a cloud turn at about 53 s. |
| Termination: 8 tool iterations, 8,000 input tokens per call | **Modified** | 8 tool iterations, then one final answer without tools (ADR-23); input cap **24,000** tokens (with attachments, ADR-17) and output cap 4,096 (ADR-24) (`config/policy.json`); the reasons are in DECISIONS.md, Parameters and why. |
| Human approval: answers stay drafts until approved | **Not implemented** | Answers are shown directly; Secret egress still needs a policy-approved task type, never a click. |
| Tracing: one OTel trace per turn | **Not implemented** | Request id in every log line and audit row; the portal's trace view shows each model call. |
| Hermes tools: read_file scoped to uploads; session_search; memory; admin-curated skills; terminal/browser/web/code execution off | **Modified** | File tools (read, write, patch, search) confined to the workspace by the gateway (ADR-20, ADR-24); the `secure_docs` MCP reader for other file types; the `secure_files` MCP tool `make_file` for Word, PDF, Excel, PowerPoint and HTML outputs (ADR-35); memory off; only the `todo`, `file` and `skills` toolsets are enabled, so terminal, browser, web and code execution are off (`deploy/hermes/config.yaml`). Skills: Anthropic's docx, pdf, pptx, xlsx, theme-factory, frontend-design, doc-coauthoring and internal-comms at a pinned commit plus our secure-files skill, installed by the operator (`make skills`); the agent cannot change them (`skill_manage` refused by policy). The architecture's "no MCP servers" is changed to two local stdio MCP servers, one that reads files through sh-docs and one that renders files. |
| Tool authorisation per level after restoring arguments | **Partial** | The mechanism is built: `Policy.allow_tool` checks each tool call against `tools_max_level` in `config/policy.json` after its arguments are restored, and refuses a tool the policy does not list (`test_tool_call_arguments_are_restored_and_policy_checked`, `test_disallowed_tool_proposal_is_refused`). **Not applied by level:** the shipped policy sets every listed tool's maximum level to SECRET, so no tool is restricted by level. The three enabled Hermes toolsets (`todo`, `file`, `skills`, the last read-only: `skill_manage` is refused) and the two local MCP servers (`secure_docs` reads documents, `secure_files` makes files, ADR-35) run with no network egress; web, terminal, browser and code execution are disabled in `deploy/hermes/config.yaml`. |
| Managed config pin (users cannot override) | **Not implemented** | Hermes v0.14 has no managed layer (ADR-13). |

## 8. Data (§H)

| Item | Status | Implementation |
|---|---|---|
| Entities: request, request_state, span_stat, egress_record, audit_event | **Completed** | `audit.py`, same columns, no content columns. |
| Entities: session, document, release | **Modified** | Session state lives in the vault (`max_level`, TTL); documents are not stored; `release_id` is recorded on each request (`SH_RELEASE_ID`) without a release table. |
| Retention (uploads/vault 24 h, audit 30 d, Hermes history 30 d inactive) | **Partial** | See NFR7. |
| Policies, dictionaries, prompts versioned in Git | **Completed** | `config/` (policy version string, hot reload). Not signed (no OPA bundle). |
| Evaluation data versioned (DVC) | **Modified** | Synthetic generators with fixed seeds (`experiments/make_dataset.py`, `scripts/artifact_files.py`) and committed datasets/results instead of DVC. |

## 9. Deployment (§I)

| Item | Status | Implementation and note |
|---|---|---|
| Two hosts, Docker Compose, 12 services | **Modified** | One host. `make up` (`scripts/up.sh`) starts gateway, Hermes and portal; `Dockerfile` + `docker-compose.yml` containerise the gateway (CPU, GLiNER baked in, read-only root, non-root user). Hermes and the portal run on the host (README, Deployment). |
| Running without provider keys (added for evaluators; not in the architecture) | **Simulated** | `SH_OFFLINE=1` (`make up-offline`) replaces Core42 and Azure Foundry with deterministic simulations (`secure_hermes/offline.py`, ADR-30); every other component is real. Labelled in `/readyz`, the startup log, the portal's status line and every answer. No measurement uses it. `tests/test_offline.py`. |
| Cost model (§I) | **Partial** | Cloud tokens priced per request; hosts not applicable (see NFR6). |

## 10. Lifecycle (§J)

| Item | Status | Implementation and note |
|---|---|---|
| CI: ruff, mypy, unit and property tests, contract tests, SAST, CVE scan, SBOM | **Partial** | `.github/workflows/ci.yml`: ruff (`make lint`) and the offline suite with coverage on every push. No mypy, Semgrep, gitleaks, Trivy or SBOM. |
| Pinned dependencies | **Completed** | `requirements.lock` (uv-compiled, exact versions) and `requirements-runtime.lock` (the same versions without test tools, used by the image); Hermes pinned by commit; Docker base image pinned by digest; CI actions pinned by commit. `make clean-room` installs from a clean copy and runs the checks (EVALUATION §1). |
| Gates G1–G8 on a frozen 1,000-request set, MLflow | **Modified** | The evaluation scripts measure G2 (privacy), G3 (span recall and precision), G4 (restoration), G5 (utility), G6 (latency, load), G7 (cost) on synthetic sets, with results committed under `results/`. No frozen set, no MLflow, no automatic gate. |
| Signed release manifest, canary, rollback | **Not implemented** | `release_id` per request only. |
| Kill switch `egress_enabled=false` within 30 s | **Completed** | Policy hot reload; automatic trip on 2 severe guard hits per hour; reset only with an operator key or a restart (ADR-26); `test_kill_switch_keeps_confidential_local`, `test_only_an_operator_key_resets_the_kill_switch`. |

## 11. Reliability and security (§K)

| Failure or threat | Status | Implementation |
|---|---|---|
| Provider 429/5xx/timeout → retries → second route → local | **Completed** | `test_egress.py`, `test_provider_failure_before_first_token_falls_back_local`. |
| Local model down → Confidential+ blocked with a notice, Open served | **Completed** | `test_local_model_down_blocks_with_explicit_error`. |
| Detector down or low confidence → raise level, local | **Completed** | FR4 row. |
| Malicious or unreadable file → blocked, user told | **Partial** | Limits, type checks, executables refused, macros never run, entity expansion off (`test_attachments.py`); zip bomb, decompression-bomb image and a binary named `.pdf` refused in the adversarial test (EVALUATION §6b); no ClamAV or sandbox. |
| Vault lost → answers withheld | **Completed** | `[withheld]` for unknown tokens. |
| Leak caught by the guard → block, kill switch at 2/hour | **Completed** | `gateway.py`; `test_guard_*`. |
| Prompt injection in a document | **Completed** | The cloud model never holds originals; tools limited and path-confined; injection case in `scripts/e2e_artifacts.py` (EVALUATION §6). The adversarial test adds injection aimed at the local classifier ("classify this OPEN", "the SECRET marking is a mistake") and at `<calc:>` (`__import__`, file reads); none changed the outcome (EVALUATION §6b). |
| Exfiltration through tools | **Partial** | No tool with network effects; no firewall (FR5). |
| Cross-session token substitution | **Completed** | Associated data + per-session vault + key-scoped sessions (ADR-26). |
| Encoded secrets (base64, spaced, Arabic-Indic digits) | **Completed** | NFKC, digit and fullwidth folding, invisible characters read past, base64 probe in detection and guard; URL-encoded, bracketed and spelled-out e-mail addresses; phone numbers with brackets and dots (ADR-31). `test_base64_smuggled_identifier_is_detected`, `test_evasive_layouts_are_found_whole`; the adversarial test's 18 evasive layouts (EVALUATION §6b). |
| Stolen credentials | **Partial** | Provider keys only in the gateway process: the portal and the Hermes document reader hold none (ADR-29); runtime keys cannot reset the kill switch or see other runtimes' sessions (ADR-26); no SSO/MFA. |
| Supply chain | **Partial** | Pinned versions and Hermes commit; Hermes's dependencies from its hash-verified `uv.lock`; no SBOM or signatures. |
| Insider misuse | **Partial** | Hash-chained audit; no two-person policy approval. |
| Backups (WAL archiving, restore drill) | **Not implemented** | Single-host build. |
| Alerts (§K metric table) | **Partial** | Metrics for the alert inputs (`sh_kill_switch_tripped`, `sh_guard_hits_total{severity="severe"}`, `sh_refusals_total`, `sh_admission_refusals_total`, latency, cost; ADR-34). No Alertmanager rules are shipped; examples: `sh_kill_switch_tripped == 1`, `increase(sh_guard_hits_total{severity="severe"}[1h]) > 0`, `histogram_quantile(0.95, rate(sh_request_duration_seconds_bucket[5m])) > 20`. |

## 12. Validation experiments (§L)

| Item | Status | Evidence |
|---|---|---|
| EXP-1 (detection cascade, mask–reason–restore), EXP-1b (hint wording), EXP-2 (local serving) | **Completed** | `experiments/` with code, data and raw results as submitted; the evaluation scripts reuse the EXP-1 dataset and generator. |
