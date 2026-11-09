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
| **ADR-14** Images | *Superseded by ADR-17.* Images and scans are read locally into text (transcription, description, visual elements); the text is masked; pixels never leave. | Image redaction with EgoBlur/OWLv2 (§D step 4) needs a GPU host | The cloud model reasons from a description, never the image itself |
| **ADR-15** Session level | A session's level only rises, and later turns are classified on their new content only | Each turn need not re-classify the whole history, and a Secret session cannot drift down | Once a session reaches Secret, the rest of it stays local |
| **ADR-16** Portal | The portal is rebuilt on the **AIN Agentic Platform's Assistant UI/UX**, at the user's request: sidebar (New chat, Search, Chats, Library, Arabic/theme toggles), dated serif greeting, teal composer with Agent/Chat, model, "+ Files & sources", Masking, Template, and Temporary/Sovereign switches; answers carry level/lane/masked/cost chips and a "How was this built?" trace showing exactly what the cloud model saw. Output files are made by **Hermes itself** with its file tools (write_file in `var/workspace`); the portal's Library only lists and serves them, and each answer links the files it created. Its design tokens (colours, type scale) come from AIN's `tokens.css`; the code is new, self-contained (one page + a FastAPI backend-for-frontend) and talks to the **Hermes API server**, so the chain is browser → portal → Hermes → gateway (§B, I1/I3). **Considered and kept as an alternative:** Hermes's own web dashboard (`make hermes-ui`); reusing AIN's frontend code directly (16,000-line `researcher.js` bound to AIN's backend). | The user asked for AIN's UX; Hermes's dashboard is a terminal in a browser. Copying AIN's code would couple the deliverable to a production system and make it unreproducible for graders. | No login (bound to 127.0.0.1); chats are kept in the browser's local storage on this machine (Temporary chats are not); one Hermes runtime per `make up`, with per-conversation gateway sessions (ADR-13). |
| **ADR-17** Attachments of every type | A document service (sh-docs) turns any attachment into labelled text **locally**: PDF (text + scans), Word/Excel/PowerPoint, legacy .doc/.xls/.ppt + OpenDocument + RTF (LibreOffice), EPUB, HTML, XML, JSON, CSV, text/code, e-mail (.eml/.msg) with attachments, ZIP/TAR, SQLite, Parquet, images (Core42 `gpt-4o` vision; Tesseract fallback), audio and video (ffmpeg + faster-whisper, offline). Purview/MSIP labels and markings set the level; visual elements raise it (signature → Confidential, ID document → Sensitive). The text then goes through the normal masking. Three ways in: the portal's "+ Files & sources" (`POST /v1/documents`), image/file parts inside chat messages (converted by the gateway), and an MCP tool (`read_document`) any Hermes front end can call. | "Mask locally" for every modality with one mechanism: everything becomes text first, so detection, masking, the guard and restore apply unchanged. The MCP reader replaces a terminal tool, which could send restored values over the network (§K). | Pixel-level redaction is not built, so the cloud never sees images (only descriptions). Vision runs on Core42 (ADR-6). Legacy-format conversion needs LibreOffice (not in the Docker image). Arabic PDFs with a visual-order text layer are read by the vision model, which can misread small text. |
| **ADR-18** Classifier input | The local classifier judges only the conversation (user, assistant, tool messages), not the agent's system prompt; the system prompt is still detected and masked, **at every level including Open**. | Found in the portal: Hermes's system prompt (host name, home path with the user's name) pushed a public question to Sensitive at 0.6 confidence, then Secret. Alone, the question is Open at 1.0. | Content an agent injects into its system prompt (e.g. memory) is masked but does not set the level. Memory is off in this deployment. |
| **ADR-19** Sovereign switch | A `[[SH-LOCAL-ONLY]]` marker anywhere in a turn sends it to the local lane; the portal's Sovereign switch adds it, mirroring AIN's Sovereign mode. | Users can choose a sovereign answer for any question | A marker can only make a turn more restrictive, so it needs no authentication |
| **ADR-20** Hermes file tools | Hermes's `file` toolset (read/write/patch/search, no network) is enabled in its workspace; terminal, browser, web and code execution stay off. Tool-call arguments are restored before Hermes runs them, so files hold real values; the cloud only ever wrote tokens. | The user asked for Hermes's own outputs rather than a custom exporter | Office formats (.docx/.xlsx) would need code execution, which stays off (§K exfiltration); Hermes writes Markdown, CSV, HTML, JSON and text |
| **ADR-21** Show the model's thinking | GPT-6.1 Sol runs at reasoning effort **medium** with `reasoning.summary: detailed` (`config/models.json`). The summary arrives over masked text; the gateway restores it with its own stream restorer, plus a display-only pass for tokens the summariser paraphrases ("org3" → the value of `[ORG_3]`, only when that token is in the session vault). It streams to Hermes as `reasoning_content` (Hermes's own UIs show it with `display.show_reasoning: true`) and is kept per request **in memory only**, never in the audit or the content-free receipts, dropped with the vault. The portal reads it from `GET /admin/sessions/{id}/thinking` while the turn runs and shows it with Hermes's live tool steps (`event: hermes.tool.progress`), as AIN does. Hermes's API server does not forward reasoning itself. | The user asked why the thinking was hidden: Hermes and AIN show it. At effort low GPT-6.1 skipped reasoning on 4/4 probe prompts, so there was nothing to show | When the model reasons, the first token comes 2–4 s later (probe: 1.2 s → 3.4–5.7 s); simple questions still skip reasoning (EXP-1 p95 3.2 → 3.3 s). The summary is a model's paraphrase, not the raw chain of thought. Restored reasoning sent back by Hermes in later history is dropped by the segmenter's key allow-list |
| **ADR-22** The model's own turns go back as written | Rank tags are added to user, system and tool text only, never to the model's own messages or tool-call arguments. A value the gateway computed from the model's `<calc:>` formula is shown back to the model **as that formula** (the vault records token → formula), in its own turns and in tool results, and is left out of rank tags. | Found in the portal: an agent turn wrote a brief, then rewrote it until the 8-call tool limit stopped it. Its earlier call came back with tags it never wrote and its computed premium as a new `[AMOUNT_3]`, which also shifted every rank ("rank 2 of 4"); its summary said "the placeholders tool isn't working" | The formula costs a few more tokens than a token. A computed value that the user also types elsewhere is shown as the formula in the model's own turns and as a token in the user's |
| **ADR-23** The model's own text goes back as written; JSON escapes are word boundaries; the tool limit ends with an answer | (1) **Echo memory.** For every tool call and answer, the vault keeps each line the gateway restored with the masked line the model wrote (sealed like every value). When restored text comes back, in the model's own call or in a tool result that echoes it (a file read back, a diff), that line is put back exactly as the model wrote it, with no new detection. (2) **Words the model wrote** (kept masked, never originals) are not proposed again by the statistical detectors. (3) **Plausible spans only**, from GLiNER, the local model and the guard's NER rescan. A name made only of generic nouns (`sanitizer/generic.py`: "User", "Vendor", "Winner"…) is dropped, as are a Latin phrase whose words are mostly lower-case, an amount without a number, and an ID without digits. (4) **JSON escapes** (`\n`, `\"`) are blanked to spaces, keeping offsets, before rules, dictionaries, NER, session terms and the guard look at a text. The guard also decodes `\uXXXX` escapes for its vault match. (5) At the **tool limit**, the turn gets one last call with `tool_choice: none` and a note to answer now; a further round is still refused with 422. (6) An answer Foundry filters (`incomplete: content_filter`) is reported as `content_filter`, not `length`. (7) `<calc:>` tracks money dimensions: an amount divided by an amount is a plain ratio ("95.43%"), not "AED 95.43%". (8) **Portal**: "table" no longer means "write a file"; an empty answer is explained from the gateway's error code; "masked" counts distinct values. Rules, dictionaries and vault values are always masked, and the guard's vault match is not relaxed. | Found in the portal (2026-11-09). "Put the comparison in a table" made the agent write a CSV. Its header came back as `[ORG_5],[AMOUNT_4],[ORG_6],[ORG_7]` and "Winner" as `[PERSON_4]`, so it rewrote the file eight times. The gateway refused the ninth call, and Hermes's streaming API turned that error into an empty answer. "491 masked" was the same nine values counted again on every call. "User" in Hermes's system prompt had been masked as a PERSON, so every "user" in the agent's instructions read "[PERSON_1]". The stress test (`scripts/stress.py`, EVALUATION §5) then found the restored CSV line "AED 2,795,000,100" re-detected as one new amount, with five identical patches of it. It also found that a name, IBAN or Emirates ID at the start of a line in a JSON tool result went out unmasked: the escape's "n" defeated every word boundary. | A generic word used as a one-word name ("Director") is not masked by the statistical detectors; rules and vault values still are. A string the cloud model wrote itself stays visible when a user or document later uses it. Echo matching is by exact line, so a line a tool changed is detected afresh. The last call at the tool limit may leave a task half done; the answer says so. Rank tags are still added to tool text, and restore strips them. |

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
| FR2 Mask text, PDF, DOCX, PPTX, XLSX and images | **Done (text-based)** | Every attachment type becomes text locally and is masked (ADR-17): 54 tests in `tests/test_attachments.py`; attachment evaluation in EVALUATION.md §2b. Image *pixel* redaction is replaced by never sending pixels. |
| FR3 Exact restore; unknown or foreign tokens withheld | **Done** | `test_restore.py`: exact and repaired tokens, `[withheld]`, cross-session, a streaming property test (400 random chunkings per run; 30,000 run once after two edge cases were found), `<calc:>`, JSON-safe tool arguments. Live: **322/322** tokens exact. |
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
| ADR-2 Typed tokens + local rank tags | **Done** | `masking.py`; `test_rank_tags_*`; tags appear in the outbound payload (`test_confidential_turn_masks_everything_and_restores`). Tags go on user, system and tool text only (ADR-22): `test_rank_tags_never_change_the_models_own_tool_call`, `test_computed_values_come_back_to_the_model_as_its_formula`. |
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
| sh-docs (parsing, labels, OCR) | **Done (in-process)** | `secure_hermes/attachments/`; `POST /v1/documents`; MCP server. **Not built:** MinIO storage (nothing is stored), ClamAV scanning, gVisor sandbox; limits (size, pages, members, zip bombs, entity expansion) are enforced in code. |
| sh-portal | **Done (single user)** | AIN-style web app (ADR-16): chat, attachments, the model's thinking and live tool steps (ADR-21), privacy trace, Library of generated files, Arabic RTL, Sovereign and Temporary modes; `tests/test_portal.py`; screenshots in `docs/images/`. |
| Keycloak/OIDC login | **Not built** | Portal bound to 127.0.0.1; gateway keys are bearer tokens. |
| Observability stack (OTel, Prometheus, Grafana) | **Not built** | Content-free logs and the audit DB provide traces per request id. |
| Container deployment (§I) | **Done (single service)** | `Dockerfile` (deps layer, GLiNER baked in, offline, non-root, read-only root fs) + `docker-compose.yml`; built and smoke-tested on 2026-11-08 (EVALUATION.md). |
| CI/CD, cosign, canary (§J) | **Not built** | Pinned `requirements.lock`; tests run with `make test`. |
| Admission control (§G) | **Not built** | No per-user rate limit or queue. |
