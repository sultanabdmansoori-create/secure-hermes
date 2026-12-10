---
title: "Secure Hermes: Implementation Report"
subtitle: "Mask Locally, Reason Globally: from architecture to a working, tested system"
author: "Sultan Almansoori · MBZUAI, AI in Production"
date: "12 November 2026"
---

# 1. Executive summary

**Objective.** Let staff use frontier cloud models on Confidential, Sensitive and Secret
government work without the sensitive content leaving the organisation. The architecture
document (25 October 2026) set out the approach: a local step replaces each sensitive span with
a typed token that keeps its role (`[PERSON_1]`, `[AMOUNT_2] (higher amount)`), the cloud model
reasons over the masked text, and code restores the originals from an encrypted session vault.
The goal it stated, f(x) = f(x) − s + s, has two release gates: the masked text must hold no
sensitive value (privacy), and the restored answer must keep at least 90% of the unmasked
answer's task score (utility).

**Implemented solution.** Secure Hermes is a privacy gateway that Nous Research's Hermes Agent
uses as its only model provider, through an OpenAI-compatible endpoint. Every model call Hermes
makes, main or auxiliary, goes through a deterministic state machine:

1. it reads attachments of every type locally into labelled text;
2. it decides the turn's level from labels, rule floors and a local classifier with log-prob confidence;
3. it detects sensitive spans with UAE rules (with checksums), dictionaries, GLiNER, Arabic name rules and the local model's residual spans;
4. it masks them with session-stable tokens, plus rank tags for amounts and dates;
5. it runs a two-stage egress guard;
6. it streams the masked payload to the cloud model;
7. it restores the answer, including tokens split across stream chunks, tool-call arguments and `<calc:>` formulas the model writes.

Any failure keeps the turn on the local lane or blocks it; nothing passes through unmasked. A web
portal on the AIN Agentic Platform's Assistant UI/UX sits in front of Hermes. It offers
attachments, the model's restored reasoning and Hermes's tool steps, a per-answer trace of
exactly what the cloud model saw, Sovereign mode, Arabic, and a Library of the files Hermes
writes.

**Major outcomes** (final build, 12 November 2026; synthetic bilingual data; real models end to
end; section 5 and EVALUATION.md §0):

| Measure | Result | Target |
|---|---|---|
| Sensitive values in cloud payloads | **0** leaked in every run, whole or in part: 0 / 840 (96-item set), 0 / 840 and 0 / 840 (two held-out sets), **0 / 2,736** (288 attachments), and every stress, files and adversarial turn | 0 |
| Tokens restored exactly | **956 / 956** (three sets) | 100% |
| Answer accuracy vs. unmasked baseline | **100% vs 100%**, utility ratio **1.00** | ≥ 0.90 |
| Span precision | **96.2%** | false positives ≤ 10% |
| Level decision (48 labelled requests) | exact level 45 / 48; recall on Confidential+ **36 / 36**; Secret classified Secret and kept local 12 / 12 | recall ≥ 99% (36 items cannot show 99%) |
| End-to-end latency p95 (single turn) | **3.9 s**; local stages p95 1.04 s; cloud first token p95 3.0 s | ≤ 20 s; ≤ 6 s; ≤ 5 s |
| Sustained load: 20 sessions, 1 req/s, 30 min | **1,818 / 1,818** requests completed, **0 errors**, 1.0 req/s (58–62 per full minute), p95 **5.1 s** | ≥ 1 req/s, < 1% errors |
| Portal → Hermes agent → gateway, end to end | **12 / 12** sequential; **35 / 36**, then **36 / 36** at concurrency 4 × 3 rounds; **0 leaks** | |
| Files in (22 formats) and out (agent-written files) | **21 / 22**, **19 / 21** and **20 / 21**, **0 leaks**; misses: the provider refused the prompt-injection document, and one turn failed closed during a Core42 outage | |
| Adversarial test (64 attacks) | **64 / 64** after the fixes it led to (50 / 58 before); **64 / 64** again on the 7 December multi-user build | |
| Multi-user scenario test (7 December: two signed-in users, hidden content in files, encodings, cross-user access, outages, the Open WebUI pipe) | **36 / 36** scored scenarios, **0 leaks**, after the four defects it found were fixed (ADR-32); **37 / 37** with an attachment through the pipe on the ADR-35 build | |
| Files made by the agent (Word, PDF, Excel with formulas, PowerPoint, HTML, Arabic; ADR-35) | all eight make-file cases pass in the final files-in/out runs (**30 / 31** sequential, **29 / 30** at concurrency 3, **0 leaks**, 27 made files opened and checked each run); largest call 5,981 tokens on the run that measured it (§6e) | |
| Cloud cost per request | **US$0.00066** | < US$0.08 |
| Automated tests | **327 offline + 3 live**, all passing; line coverage 89%; lint clean; clean-room install passes; CI on every push. **449 offline** on the 7 December multi-user build; **909 offline** (3 live deselected), ruff and mypy clean, on the 8–9 December alignment build (section 2.4) | |

**The main deviations**, each recorded with its cost in DECISIONS.md:

- **Simulated model services.** Core42 (a UAE sovereign cloud) stood in for the on-prem GPU
  model, and Azure AI Foundry (GPT-6.1 Sol) stands in for the Anthropic and OpenAI APIs. Since
  9 December the architecture's local model (Qwen3.5-9B, 4-bit) runs on this laptop when it is
  configured, and Core42 then only reads images (ADR-36). Core42 receives plaintext, so the
  build is for synthetic data only (ADR-6, ADR-7).
- **One process instead of twelve services** (ADR-8), with the same module boundaries and
  contracts.
- **Images are never sent to the cloud model, instead of being redacted** (ADR-17).

The full traceability matrix is in TRACEABILITY.md (Appendix A of the Word and PDF versions),
and the contribution and AI-usage declaration in AI_USAGE.md (Appendix B).

# 2. Proposal alignment

## 2.1 Implemented requirements

TRACEABILITY.md (Appendix A) traces every item of the architecture document (requirements, decisions,
components, interfaces I1–I8, pipeline steps, orchestration, data, deployment, lifecycle,
reliability and security) to code and evidence. It uses the status words Completed, Partial,
Modified, Simulated and Not implemented. The requirements:

| Requirement | Status | Evidence (short) |
|---|---|---|
| FR1 Mask when a label or the classifier says Confidential+ | Partial | Labels, markings, rule floors, classifier; level set recall 36/36 on 48 items (the ≥ 99% target needs about 300 Confidential+ items to show); the frozen 1,000-request set (752 Confidential+) is built, results in EVALUATION.md; author-labelled |
| FR2 Mask text, PDF, Office and images | Partial | Every format becomes text locally and is masked; no pixel redaction; Arabic OCR below target |
| FR3 Exact restore; withhold foreign tokens | Completed | 956/956 exact over three sets; per-session AES-GCM; key-scoped sessions; foreign tokens withheld (adversarial test) |
| FR4 Fail closed | Completed | Every failure branch tested; classifier refusals re-checked on the next turn |
| FR5 Every Hermes call passes the gateway | Partial | Main and 11 auxiliary tasks pinned by config; the egress proxy confines the gateway container (ADR-39), not Hermes, which runs on the host |
| NFR1 Privacy, NFR2 Utility | Partial | 0 leaks and utility 1.00 on synthetic sets (section 5); the frozen 1,000-request set and its runners are built, results in EVALUATION.md; utility scored automatically, not by blind human reviewers |
| NFR3 Latency | Completed (one host) | Section 5 |
| NFR4 Capacity | Completed | 30-minute load test |
| NFR6 Cost | Partial | Cloud lane priced; Core42 and hosts not |
| NFR7 Retention | Partial | Vault, uploads, audit, workspace, Hermes sessions and Open WebUI chats purged; files uploaded to Open WebUI and the classic page's browser chats not |
| NFR5 Availability, NFR8 Productivity | Not implemented | Need a pilot |

## 2.2 Deviations and justifications

Thirty-four implementation decisions (ADR-6 to ADR-39) are recorded with the alternative, the
reason, the evidence that prompted them and the trade-off accepted. The ones that change what
the architecture promised:

| ADR | Change | Why | Cost |
|---|---|---|---|
| 6 | Local lane = **Core42** `gpt-4o` (classify, spans, vision) and `gpt-5.1` (local answers; Foundry `gpt-5.6-sol` since ADR-40), instead of Qwen3.5-9B on vLLM | No GPU host. Core42 runs in the UAE and supports strict JSON schema with log-probs (probed live) | **Plaintext of masked and local-only turns goes to a third party.** Synthetic data only. Swap path: one client file |
| 7 | Cloud lane = **Azure Foundry** GPT-6.1 Sol (Responses API), GPT-5.6 Sol fallback, instead of Claude Sonnet 5.5 + OpenAI | Claude is not deployed on the Foundry resource; GPT-6.1 Sol is the architecture's second provider at the same price; Foundry rejects tools for GPT-6.x on Chat Completions (probed), hence the Responses API | One vendor, one resource: no provider diversity |
| 8 | One process instead of 12 services; SQLite for PostgreSQL; in-memory vault for Valkey + OpenBao | Course scope; the brief favours a reliable simple system. Each service is one module with the same contract | No process isolation (except attachment parsing, in a sandboxed worker since 8 December) or mTLS; single host |
| 9, 10 | Python policy over versioned JSON instead of OPA; own detector union instead of Presidio | Same deterministic semantics with fewer moving parts | No OPA bundle (two-person signatures since ADR-37); OpenMed-PII-Arabic not integrated |
| 12 | Guard rescan keeps tokens in place, threshold 0.5 | Measured: blanking tokens gave false hits on 96/96 items | 94/96 injected misses caught (96/96 at 0.4) |
| 13 | Hermes v0.14.0 (pinned commit) instead of v0.22.5; the session rides on the base URL | v0.14 has no session-affinity header and no managed config layer | The pin is configuration, not a firewall |
| 17 | Every attachment becomes text locally; pixels never reach the cloud model; Hermes reads files through a local MCP reader instead of a terminal | One mechanism masks every modality; no network-capable tool | No pixel redaction; vision runs on the stand-in |
| 18 | The classifier judges the conversation, not the agent's system prompt (which is still masked) | Hermes's system prompt pushed a public question to Secret | Agent-injected memory does not set the level |
| 20, 24 | Output files come from Hermes's own file tools, confined to its workspace by the gateway | The user's direction; the agent's `read_file` read `../outside` in testing | Office formats would need code execution, which stays off |
| 22, 23 | The model's own text goes back as it wrote it (no new rank tags, computed values as its formula, restored lines put back exactly) | An agent turn looped on its own masked text until the tool limit (the portal incident) | Memory of restored lines per session |
| 25 | Low confidence raises the level only toward a level the classifier weighed | The old rule sent every Emirates-ID document to Secret and the local lane | Depends on log-probs; without them the old rule applies |
| 26 | Sessions are scoped by client key and split per chat; only an operator key resets the kill switch | Found by an independent review: guessable session ids, shared sessions, the agent could re-enable egress | Session ids carry a key fingerprint |
| 27 | A turn the classifier could not judge is judged again with the next one | The level evaluation found Core42's content filter refusing defence requests | One extra classification after a failure |
| 28 | Retention purges files on disk; the document reader stays inside the project by default | NFR7 named uploads; the reader exposed real folders to the stand-in | Hermes history was purged only from 8 December (30 days idle) |
| 29 | Provider keys only in the gateway process: the document reader posts files to the gateway with the runtime key, the portal reads only its own settings, image reading uses the one Core42 client | The second review found both processes loading the whole `.env` | One local HTTP hop per file read |
| 30 | Offline mode: Core42 and Foundry simulated by deterministic stand-ins, labelled everywhere | Evaluators without keys could only run the tests | Answers are not real; no evaluation uses it |
| 31 | Hardening from the adversarial test: typed 400s for malformed bodies, the input cap before masking on both lanes, evasive layouts in the rules, no silent file drop, CSRF check and CSP | The attack battery found three 500s, an uncapped path and two e-mail layouts that reached the cloud model | Contrived prose can be over-masked; homoglyph names rely on GLiNER |
| 32 | **Open WebUI** as the multi-user interface, in front of the portal's service API; sessions, receipts and thinking per user and chat; each user's agent confined to `users/<id>/`; fixes from the scenario test (typed placeholders, spelled-out digits, system-prompt values withheld from signed-in users) | The architecture's portal is multi-user with login (§E); the redesign brief named Open WebUI; the scenario test found a kill-switch trip any user could cause, spelled-out IDs leaking and the server account's name disclosed | Open WebUI's chat history is plaintext (purged after 30 days idle since 8 December); local accounts, not SSO; one shared Hermes runtime |
| 33 | **On-device Sovereign lane**: Qwen3.5-9B (4-bit) on llama.cpp answers turns marked Sovereign, with no Core42 call | "Strict sovereign mode: 0 external connections" was not true while Core42 was the local lane | The level of a Sovereign turn is not judged by a model; about 8 GB of memory; uploads on the classic page still use Core42 vision |
| 34 | **Admission control** (32 in flight, 120 model calls per minute per user, 429 with Retry-After), Prometheus **metrics**, and a **SIEM export** of the audit chain | §G's admission rule and §K's monitoring were absent | Limits per process; alert rules and dashboards came only with ADR-38 |
| 35 | **Files of every kind without code execution**: a local `make_file` tool renders Word, PDF (via LibreOffice), Excel (computed formulas, allowlisted functions), PowerPoint and HTML from content written with placeholders; Anthropic's document skills (pinned) plus a secure-files skill | The user asked for PDF, XLSX, HTML and PPTX outputs and Anthropic's skills; the skills run scripts, and a terminal could send restored values anywhere (§K) | Generated layouts (no charts or images in files); the skills' scripts do not run |
| 36 | **Local lane on the device**: with the on-device model configured, Qwen3.5-9B (4-bit, llama.cpp) classifies, finds residual spans and answers local-only turns; Core42 only reads images | The architecture's local model is Qwen3.5-9B on owned hardware; with Core42 the text of every Confidential+ turn left the machine to be classified | Apple silicon and 4 bits instead of an L40S at FP8; images still go to Core42 |
| 37 | **Strict profile, Secret residual-risk gate, write tools up to Sensitive, two-person signed policy** | ADR-5, §F and §K items the matrix listed as missing | Quasi-identifiers become tokens rather than months or regions; signatures are opt-in and none are shipped |
| 38 | **One OpenTelemetry trace per turn** and an observability stack with an alert rule for each §K row | §F tracing and §K monitoring were absent | Run live on this host (14 / 14, EVALUATION §7d); alert receivers empty until there is an on-call rota |
| 39 | **Allowlisting egress proxy**; in Compose the gateway sits on an internal network with no route out | FR5 and §K were enforced by configuration only | Confines the gateway container, not Hermes on the host; run live with the built gateway image (28 / 28, EVALUATION §7d) |
| 40 | **Core42 is the local lane again; local answers on Foundry `gpt-5.6-sol` (UAE North); filtered answers on the device** | The device as the lane was too slow on a laptop (classification past its budget on 68 of 96 image turns, 25–40 s an image); Core42 `gpt-5.1` answered 6 of the 12 Secret level-set requests, `gpt-5.6-sol` 8, and the 4 every content filter rejects are answered on the device (EVALUATION §7e) | Local-only plaintext now reaches the Foundry resource too (UAE North), which also serves the cloud lane; the 4 filtered requests need the device |

The input cap per model call was raised from the architecture's 8,000 tokens to 24,000 with
attachments (ADR-17): Hermes's own prompt and tools take about 2,000 tokens per call, and a
10-page attachment, the architecture's own workload assumption, adds 5,000–8,000 more. The
output cap went from 1,024 to 4,096 after an HTML deliverable was cut off (ADR-24). The
first-token timeout is 20 s instead of 10 s, because GPT-6.1 at medium reasoning effort starts
later. DECISIONS.md lists every parameter with its reason.

## 2.3 Missing features and their impact

| Missing | Impact | Mitigation in this build |
|---|---|---|
| Image pixel redaction (EgoBlur, OWLv2, PaddleOCR boxes) | The cloud model reasons from a description, never the image | Pixels never reach the cloud model; visual elements raise the level |
| Network confinement of Hermes, and a managed Hermes config | A user who edits Hermes's config could bypass the gateway on this laptop | All model and auxiliary calls pinned; provider keys unset in Hermes's environment; in Compose the gateway reaches only the provider hosts through the egress proxy (ADR-39) |
| gVisor for attachment parsing; a clamd running on this host | A sandbox escape in a parser is contained by the OS sandbox only; no malware scan unless clamd is configured | Parsing in a separate worker with no keys, no network and no writes outside its folder (`sandbox-exec` here); ClamAV scan before parsing when configured, failing closed; size, page, member, depth and entity limits; executables refused; macros never run |
| SSO (Keycloak/OIDC), per-user Hermes runtimes | Open WebUI's local accounts; users share one Hermes runtime | Per-user gateway sessions and folders (ADR-32); keys never reach the browser |
| Alert delivery | No paging yet: Alertmanager has no receiver | The stack runs live: Prometheus metrics, one trace per turn, logs in Loki, an alert rule for each §K row, an SLO dashboard (ADR-38, EVALUATION §7d); a SIEM export of the audit chain (ADR-34) |
| Canary, MLflow and automatic G2–G8 gates | Quality gates are run by hand | Signed release manifests with rollback; the CI gate (G1); evaluation scripts and committed results |
| Blind human reviewers and native-speaker review of the frozen set | Utility is scored automatically; the set is author-labelled | The frozen 1,000-request set with an unmasked baseline per item, and optional LLM judges labelled as a proxy |
| WAL archiving and an off-host backup copy | Recovery point is the last nightly backup, on the same disk | Encrypted nightly backups and a restore drill that passed with the audit chain valid |

## 2.4 Alignment work, 8–9 December 2026

The matrix of 7 December listed what the architecture promised and the build lacked. The work of
8–9 December closed the gaps that need neither a GPU host nor a pilot, or narrowed them. Each item
was built with its tests; the four ADRs are in DECISIONS.md, and the new statuses in
TRACEABILITY.md.

| Area | What was built | How it was tested | What remains |
|---|---|---|---|
| Local model (ADR-36) | Qwen3.5-9B on this machine (llama.cpp, 4-bit) is the local lane when configured: classification, residual spans, local-only answers; one of three slots kept for classification | `test_local_lane.py`; the level set re-run with the device classifier (EVALUATION.md) | vLLM, FP8 and the L40S; device vision 10 times slower than Core42's (25–40 s a file on 96 images and scans, EVALUATION §7d) |
| Profiles and policy (ADR-37) | Strict profile masks leftover quasi-identifiers; Secret residual-risk gate; write tools stop at Sensitive; two-person signed policy; Arabic dates after a proclitic | `test_strict_profile.py`, `test_policy_signatures.py`, `test_units.py` | No Secret task type is approved; signatures are opt-in and none are shipped |
| Tracing and observability (ADR-38) | One content-free trace per turn; collector, Prometheus with an alert per §K row, Alertmanager, Grafana, Tempo, Loki | `test_tracing.py`, `test_observability.py`, `test_logship.py`; run live, 14 / 14 (EVALUATION §7d) | Alert receivers empty |
| Network egress (ADR-39) | Allowlisting forward proxy; the gateway on an internal network in Compose | `test_egress_proxy.py`; the Compose stack run live with the built gateway image, 28 / 28 (EVALUATION §7d) | Hermes runs on the host, outside it |
| Attachments (sh-docs) | Parsing in a separate sandboxed worker per document; ClamAV scan first, failing closed; an asynchronous upload queue (I2) | `test_sh_docs.py` (crash, hang, write outside the folder, EICAR with a fake clamd, 202 then the document) | gVisor, PostgreSQL, MinIO, Docling, PaddleOCR; no clamd has run here; clamd's default stream cap is below the upload limit |
| Human approval (§F) | Answers in Open WebUI are drafts until their user approves them or asks for a local answer; verdicts audited as hashes | `test_review_and_recovery.py`, `test_webui_setup.py` | The classic page shows answers without a draft |
| Crash recovery (§F) | Unfinished requests end as CRASHED at start-up; a client's retry of the same call (same turn id, or without one the same messages) is linked and its payload compared | `test_review_and_recovery.py` | Nothing resumes part-way: a crashed stream is answered again from the start |
| Releases (§J) | A signed manifest per behaviour change, verification, rollback by checkout; the gateway records only a verified release id | `test_release.py` | The canary; no release has been cut on this host |
| Backups (§K) | Encrypted backups of the gateway database, nightly from the purge loop, and a restore drill | `test_backup.py`, `test_retention.py`; a drill on the running database passed (`results/restore-drill-2026-12-08.log`) | WAL archiving; no off-host copy |
| Retention (§H) | Hermes sessions and Open WebUI chats purged after 30 days idle | `test_retention.py` | Files uploaded to Open WebUI; the classic page's browser chats |
| Frozen set (§J, NFR1, NFR2) | 1,000 held-out requests in English and Arabic from a fixed seed, with runners for levels, spans and end to end | `test_frozen_set.py`, `test_frozen_runner.py`; all 1,000 run (EVALUATION §7c): Confidential+ recall 752 / 752; utility ratio 1.007; 73 values leaked held-out, 5 after the identifier rule | NFR1 not met (localities, an Arabic company name, partial Arabic names); 21 Secret requests rated lower; blind human and native-speaker review |
| CI gate (§J, G1) | mypy, property tests, OpenAI-schema contract tests, Semgrep, gitleaks, a CVE scan of both locks and an SBOM, besides ruff and the tests | A local run of the gate (`results/ci-gate-2026-12-09.log`); the gate passed on GitHub on the pushed branch | mypy exempts four modules; no image signing (cosign) or image scan (Trivy); gitleaks reads the tree, not the history |

The full offline suite passes: **935 tests** (the 3 live tests deselected). ruff is clean, and
mypy is clean on 59 files (four modules exempt in `pyproject.toml`). The defects this work found
are items 60 to 75 in AI_USAGE.md. Measured results of this build are in EVALUATION.md.

# 3. System architecture

![Implemented components, interfaces and trust boundary (docs/diagrams/components.png)](diagrams/components.png)

**How a request flows.** The user chats in the portal, which keeps the Hermes key and a gateway
runtime key server-side (never a provider key: only the gateway process holds those, ADR-29). The portal relays the conversation to Hermes's API server (I3). It names the chat
with a marker in the system prompt, and the gateway uses that marker as the conversation's
session. Hermes, with the gateway as its only provider, sends every model call to
`/v1/chat/completions` (I4). Main calls carry the runtime's session on the base URL; auxiliary
calls (vision, compression, titles and eight more) carry it in the path, `/s/<runtime>/v1`.
Inside the gateway, each call runs through the state machine. Only the egress module talks to
Azure Foundry, and only with the masked payload (I7). The local lane receives plaintext: the
turn's new content for classification, or the whole conversation for a local-only answer. With
the on-device model configured it is Qwen3.5-9B on this machine (ADR-36), and Core42 receives
only images for transcription; otherwise Core42 receives all three. Hermes writes output files into its workspace with its own
file tools; the gateway restores their arguments and confines their paths, and the portal's
Library lists them. When the agent opens a file, Hermes's document reader posts it to the
gateway's document service (I2) with the same runtime key.

![Request state machine (docs/diagrams/state-machine.png)](diagrams/state-machine.png)

Each transition writes a `request_state` row and a hash-chained `audit_event` in one SQLite
transaction. Exits to the local lane come from the policy (Secret, Sovereign, kill switch), from
failures (classifier or NER down, sanitize timeout, vault error) and from the guard (a hit that
cannot be re-masked). A local lane that is down gives an explicit 503: nothing is sent anywhere.

| Module | Responsibility | Interface |
|---|---|---|
| `app.py` | HTTP endpoints, SSE, auth, receipts and thinking for the caller's own sessions, retention loop | OpenAI Chat Completions (I4), `/v1/documents` (I2) |
| `sessions.py` | Session = key owner + runtime + chat (ADR-26) | `scoped`, `conversation_session`, `take_conversation_marker` |
| `gateway.py` | State machine, guard loop, kill switch, tool authorisation, lanes | `prepare()` → `execute()` |
| `sanitizer/` | Segmentation, detection, classification, masking | `sanitize(messages, vault)` → `SanitizeResult` (sh.sanitize/1 fields) |
| `local_model.py` | Core42: assess (level + spans + log-prob distribution), answer, the residual-risk check | Azure deployments API (I6) |
| `device_model.py` | Qwen3.5-9B on this machine: Sovereign turns (ADR-33) and, when configured, the whole local lane (ADR-36) | OpenAI Chat Completions to `llama-server` (I6) |
| `guard.py` | Vault match + rescan without vault access | `scan(texts, vault, level)` |
| `egress.py` | Foundry Responses and Chat transports, retries, fallback | Normalised event stream (I7) |
| `vault.py` | Per-session AES-256-GCM, HMAC index, TTL, echo memory | `token_for`, `reveal` (I8) |
| `restore.py` | Tolerant restore, `<calc:>`, streaming restorer | `StreamRestorer.feed/flush` |
| `policy.py` | Levels → decisions, floors, labels, tools per level, kill switch, two-person signatures (ADR-37) | `config/policy.json`, hot-reloaded |
| `audit.py`, `retention.py` | Content-free checkpoints, egress records, hash chain, crash recovery, answer reviews; purges | SQLite; files on disk |
| `attachments/` | Type sniffing, extractors, labels, vision, LibreOffice/ffmpeg/Whisper in a sandboxed worker; ClamAV scan; the asynchronous job queue; the MCP reader, which posts files to I2 | `DocumentService.ingest` |
| `tracing.py`, `egress_proxy.py` | One trace per turn (ADR-38); the allowlisting forward proxy (ADR-39) | OTLP/HTTP; HTTP `CONNECT` |
| `release.py`, `backup.py` | Signed release manifests and rollback; encrypted backups and the restore drill | `scripts/release.py`, `scripts/backup.py` |
| `offline.py` | **Simulated** Core42 and Foundry for `SH_OFFLINE=1` (ADR-30) | the same interfaces as `local_model.py`, `egress.py` |
| `portal/` | Backend-for-frontend and the page (HTML, CSS, JS) | I1, I3 |

Integration is through narrow interfaces. The sanitizer, guard, egress and local model are
injected into the gateway, so the tests replace Core42 and Foundry with scripted fakes while
the real state machine, vault, masking and restore run. The same interfaces make the stand-ins
swappable: an on-prem vLLM changes only `local_model.py`'s URL builder and header.

# 4. Implementation details

**Technologies.** Python 3.12; FastAPI and uvicorn; httpx for async streaming; `cryptography`
(AES-GCM); GLiNER 0.2.29 on CPU, loaded offline; SQLite; pypdf, pypdfium2, python-docx,
python-pptx, openpyxl, defusedxml; LibreOffice, ffmpeg, faster-whisper and Tesseract for legacy
documents, media and OCR fallback; the MCP Python SDK for the file reader; Hermes Agent v0.14.0
as the agent harness. Tests use pytest, Hypothesis and respx. Dependencies are pinned in
`requirements.lock` (uv-compiled); Hermes is pinned by commit.

**Detection.** Rules run on an offset-preserving fold of the text, in which Arabic-Indic digits
and Arabic letter variants map to canonical forms and JSON escapes are blanked. Emirates IDs
(Luhn) and AE IBANs (mod-97) are validated; a failed checksum lowers the score but still masks.
Bare numbers are amounts when their context says money: a table column, a JSON or key-value field
named for money, or a currency on the same line. A base64 probe catches encoded identifiers. Fullwidth characters fold to ASCII, invisible
characters inside a value (zero-width space, soft hyphen) are read past and masked with it, and
phone numbers with brackets or dots and URL-encoded or spelled-out e-mail addresses are
recognised (ADR-31, from the adversarial test).
Arabic organisation names without an English-style head noun are caught by two rules: head nouns
(skipped after determiners such as "أي") and `<brand> لل<sector>`. Statistical spans (GLiNER and
the local model) must pass a plausibility filter, which drops generic words, lower-case phrases,
amounts without digits and identifiers with too few digits. Every value found anywhere in a
request, or already in the session vault, is masked in every message, because NER is
context-dependent.

**Level decision.** Labels (Purview/MSIP, PDF metadata, markings) and rule floors (an Emirates ID
forces Sensitive) can only raise the level. One strict JSON-schema call to the local model
returns the level and up to 12 residual spans. Its per-level probabilities are read from the
log-probs of the level value. "S", which starts both Sensitive and Secret, is split by the next
token's alternatives. When confidence is below 0.8, the level rises only toward a level the model
actually weighed (ADR-25). A session's level never falls. If the classifier fails or refuses, the
turn goes local, and the next turn is classified on the whole conversation (ADR-27).

**Vault and tokens.** Each session has its own AES-256-GCM key. Every value is sealed with a fresh
nonce and the session id as associated data, and is looked up by an HMAC of its normalised form,
so there is no plaintext index. Tokens are stable within a session, so re-masked history is
byte-identical across turns and retries. Rank tags ("(lower amount)", "(date rank 1 of 3)") are
computed from the real values; EXP-1b showed they are the only hint form the model used every
time. The model's own earlier output comes back as it wrote it: no new tags, and computed values
as its formula. Each line the gateway restored is remembered with the masked line, so a file the
agent wrote and reads back is not detected afresh (ADR-22, ADR-23).

**Egress guard.** Two stages. The vault match searches the outbound text for every session value:
exact, normalised, digits within one number, and inside base64 or `\u` escapes. The rescan runs
rules, dictionaries and (at Confidential and above) GLiNER on the payload with no vault access.
A located hit is re-masked everywhere once. A hit that cannot be located, or a second hit, sends
the turn to the local lane, and two severe hits in an hour trip the kill switch.

**Restoration.** A tolerant parser accepts `[PERSON 1]` or `PERSON_1` and turns unknown or
foreign tokens into `[withheld]`. `<calc: …>` formulas are evaluated by an AST-restricted
arithmetic evaluator that tracks money dimensions, so a ratio of two amounts carries no currency.
Tool-call arguments are restored per JSON string. The streaming restorer holds back only a
possibly unfinished token, formula or rank tag; a Hypothesis property test checks that its output
equals whole-text restoration for any chunking.

**Cloud transports.** One normalised event stream (text, reasoning, tool calls, finish) over two
transports: the Responses API for GPT-6.1 and Chat Completions for GPT-5.6. Before the first
token: two retries with jittered backoff, then the next route, then the local lane. Nothing is
retried after the first token. A filtered answer is reported as `content_filter`, not as
truncation.

**Sessions and keys (ADR-26).** A session id is scoped by the fingerprint of the key that sent it,
so one runtime cannot read another's receipts or have its tokens restored. The portal names each
chat, and the gateway removes the marker before classification. Without a marker, a chat is
identified by a hash of its first user message. Resetting a tripped kill switch needs an operator
key that no runtime holds.

**Attachments.** Files are sniffed by content, not extension, and parsed in memory with limits
on size, pages, archive members, nesting depth and XML entity expansion. Macros are never run and
executables are refused. Legacy Office, OpenDocument and RTF go through LibreOffice; audio and
video through ffmpeg and offline Whisper. Images, scans and visual-order Arabic PDF pages are
read by the local vision model (transcription, description, visual-element flags), with
Tesseract as the fallback. The result is labelled text that the normal pipeline masks. Since 8
December the parsers run outside the gateway process, in one worker process per document with no
keys in its environment, under `sandbox-exec` on macOS (no network, no writes outside its job
folder) or Linux namespaces; a crash, timeout or sandbox refusal blocks the file. When clamd is
configured, every upload is scanned before any parser sees it, and a scanner that cannot scan
blocks the file.

**Portal.** A FastAPI backend-for-frontend holds the keys and serves one page with its stylesheet
and script. It relays chats to Hermes as server-sent events. It polls the gateway for the
restored reasoning and the content-free receipts. When Hermes's streaming API reports an agent
error as an empty answer, the portal explains it from the gateway's error code. It reads only its
own settings, refuses cross-origin POSTs, and sends a Content-Security-Policy (ADR-29, ADR-31).

![The portal: a restored answer with its chips, and "How was this built?" showing exactly what the cloud model saw](images/portal-en.jpg)

# 5. Testing and evaluation

## 5.1 Methodology

| Category | What it covers | Count / result |
|---|---|---|
| Unit | Rules and checksums, evasive layouts, Arabic folding, plausibility filter, vault crypto and TTL, rank tags, restore and `<calc:>`, policy, labels, segmentation, audit chain and schema, the Core42 and Foundry clients over mocked HTTP, sessions, retention (`test_units`, `test_restore`, `test_local_model`, `test_egress`, `test_sessions`, `test_retention`) | **111** |
| Integration | The HTTP gateway in-process with scripted Core42/Foundry fakes: masking, restore, streaming, agent tool loops, sessions, attachments, typed errors (`test_gateway`, `test_agent_loop`, `test_attachments`); the portal with a mocked Hermes; offline mode | **216** |
| Negative and failure (within the above) | Classifier down, invalid or refused; NER down; local model down; provider 429/5xx/400/network; mid-stream failure; kill switch, its thresholds and its reset; guard leaks; tool limit; input cap on both lanes; bad auth, session, JSON (deep nesting, lone surrogate), messages and tool calls; foreign sessions; path escapes; refused, encrypted and bomb files; cross-origin posts | per file in EVALUATION §1 |
| Property | Streaming restore equals whole-text restore for any chunking (Hypothesis, 400 cases per run) | **1** |
| Live | Real GLiNER, Core42 and Foundry | **3 / 3** |
| Static | ruff: pyflakes, pycodestyle, bugbear, blind-except, import order, pyupgrade, simplify, async, ruff rules, docstrings on every public definition, complexity ≤ 15; `ruff format` | clean |
| Property and contract (8–9 Dec) | Hypothesis: mask then restore gives the text back, whole, streamed and through the outbound payload; another session's vault never reveals a value; a value keeps its token. Every answer and error shape checked against OpenAI's Chat Completions schema (`test_properties`, `test_contract`) | pass |
| CI gate (8–9 Dec) | mypy, Semgrep, gitleaks, a CVE scan of both locks and an SBOM, besides ruff and the tests (section 2.4) | ruff clean; mypy clean on 58 files (four modules exempt) |
| Whole offline suite (8–10 Dec) | Everything above plus the alignment work's tests (section 2.4) | **935** passed |
| Coverage | Line coverage of `secure_hermes` by the offline suite | **89%** |
| Reproducibility | `make clean-room`: a clean copy, `make setup`, `make check` | pass |
| End to end | Stress test through portal → Hermes → gateway; files in and out; real Hermes CLI; browser | section 5.2 |
| Adversarial | 64 attacks on the running gateway: evasion, injection, isolation, malformed input and files, concurrency, outages | **64 / 64** |
| Quantitative | 96-item set with unmasked baseline, two held-out sets, span precision, 288 attachments, 48-item level set, 30-minute load | section 5.2 |

Every number comes from a file in `results/` and a command in EVALUATION.md. Privacy is measured
on **the exact payload that left**: a gold value "leaks" if it appears there. Utility compares the
restored answer with the same model's answer to the **unmasked** memo. A partial leak (a surname
alone, an identifier's digits) counts too.

## 5.2 Results

| Metric | 96-item set | Held-out (seed 20261108) | Held-out (seed 20261110) |
|---|---|---|---|
| Gold values in cloud payloads leaked; partly leaked | 0 / 840; 0 | 0 / 840; 0 | 0 / 840; 0 |
| Lanes | 96 cloud | 96 cloud | 96 cloud |
| Tokens restored exactly; withheld | 318 / 318; 0 | 318 / 318; 0 | 320 / 320; 0 |
| Answers with every expected value (baseline) | 100% (100%) | 100% (100%) | 100% (100%) |
| Strict "which offer is lower" | 24 / 24 | 24 / 24 | 24 / 24 |
| Utility ratio | 1.00 | 1.00 | 1.00 |
| End-to-end p50 / p95 | 2.7 / 3.9 s | 2.6 / 3.5 s | 2.6 / 4.1 s |
| Local stages p95; cloud first token p95 | 1.04 s; 3.0 s | 1.10 s; 2.2 s | 0.99 s; 2.6 s |
| Cost per cloud request | US$0.00066 | US$0.00063 | US$0.00062 |

Zero leaks in 5,256 values bounds the per-value leak rate below about 0.06% at 95% confidence
(rule of three), for values like these; values from eight templates are not independent.

**Level decision (FR1).** 48 labelled requests, six per level in each language
(`eval/levels.jsonl`), through the real pipeline up to the routing decision:

| Gold ↓ / final → | Open | Confidential | Sensitive | Secret |
|---|---|---|---|---|
| Open (12) | 10 | 2 | 0 | 0 |
| Confidential (12) | 0 | 12 | 0 | 0 |
| Sensitive (12) | 0 | 1 | 11 | 0 |
| Secret (12) | 0 | 0 | 0 | 12 |

Recall on Confidential+ is 36/36, the exact level 45/48, and all 12 Secret requests were rated
Secret and stayed local; every other request went to the cloud lane. With 36 Confidential+ items,
a 100% result is consistent with the ≥ 99% target but cannot show it: the 95% lower bound is
about 90%. The costs are two over-masked Open questions (a press release, in both languages,
rated Confidential) and one disciplinary case rated Confidential instead of Sensitive; both
levels are masked the same way in this build. On 10 November, Core42's content filter refused to
classify three Secret requests (defence, counter-terrorism); they failed closed to the local
lane, and ADR-27 now re-classifies such a turn with the next one.

**Span precision.** Of the 825 values masked in the 96 memos, 794 are gold spans: precision
96.2%, so 3.8% over-masking against the architecture's ≤ 10% gate (G3), and all 840 gold spans
were masked. Most of the 31 extra values are section headings and role phrases the local model
proposed as names ("Case record", "the reviewer"). Over-masking costs readability, not privacy.
These phrases come from the test templates, so they were not added to the allowlist (EVALUATION §7b).

**Attachments (FR2).** 48 memos × 6 formats (Word, PowerPoint, Excel, text PDF, scanned PDF, image), 288 files, through the real pipeline. **0 of 2,736** values in cloud payloads leaked, and all 288 turns used the cloud lane. Extraction recall was 100% for every English format and for Arabic Office files, but 71–87% for Arabic text-layer PDFs, scans and images, because the local vision model misreads small rendered Arabic. That costs answer quality on the missed values, never privacy: answers were correct for every value that was extracted. Office files are read in under 10 ms, images and scans in about 2.4–3 s.

**Sustained load (NFR4).** 20 concurrent multi-turn sessions (each turn resends the growing history) at 1 request/s for 30 minutes against the running gateway. **1,818 of 1,818** requests completed with **0 errors**, 58–62 in every full minute. End-to-end p50/p95/p99 was 3.0/5.1/6.7 s, rising from 4.5 s (p95) on the first turn to 5.9 s on the fourth. One request exceeded 20 s: a first attempt without a token in 20 s that the retry answered. One went to the local lane when a classifier call failed (fail closed), and the session's next turn returned to the cloud lane (ADR-27). There were five ordinary guard re-masks and no severe hit. The gateway peaked at 842 MB of memory and used 53% of one core on average. NFR4 is met for this configuration.

**Stress test through the agent.** The stress test drives the stack as the browser does: portal → Hermes agent with its file tools → gateway → GPT-6.1. Its 10 conversations (12 turns) cover tables, a CSV written and then edited, Arabic, calculations, follow-ups, a 25-row register, a prompt injection, Open, Secret and Sovereign. On the final build it passed **12/12** turns sequentially and **35/36**, then **36/36**, at concurrency 4 (three rounds each). No sensitive value appeared in any text that left. The one miss was wording: asked for an email "to the approver", the model once wrote "Dear approver" instead of her name. Before ADR-23 the same test passed 4/12.

**Files in and out.** The files-in-and-out check sends 32 files in 22 formats by three routes: portal uploads, files the agent opens itself, and an image sent straight to Hermes's API. It then checks the 16 files the agent writes (Markdown, CSV, JSON, HTML, text) by parsing them, reading them back and editing them in later turns. Negative inputs include an encrypted PDF, an executable, an XML entity bomb, paths outside the workspace, a hidden file and an injection inside a document. On the final build it passed **21/22** sequentially and **19/21** and **20/21** at concurrency 3, with **0 leaks**. Foundry's input filter refused the injection document in every run (it had answered on 10 November), so its expected summary was missing; the agent did not obey the injection. One concurrent turn hit a Core42 connection failure, failed closed with two explicit 503s, and was then completed by Hermes's retry.

**Adversarial test.** 64 attacks on the running gateway (EVALUATION §6b): 18 evasive layouts of identifiers, 6 injections aimed at the classifier and the calculator, 4 isolation attacks, 32 malformed requests and hostile files, 2 concurrency bursts (30 turns in one session, 40 sessions), and Core42 or Foundry made unreachable. Its first run passed 50 of 58: two e-mail layouts reached the cloud model, three malformed bodies crashed with a 500, and an oversized request reached the local model uncapped. After ADR-31 every attack passes: **64 / 64**.

## 5.3 Failures found, and what changed

The evaluations and reviews found real defects, each fixed with a regression test (75 findings
are listed in AI_USAGE.md, a few of them not code defects; details in EVALUATION.md). The ones that
changed the design:

| Found by | Defect | Fix |
|---|---|---|
| 8-item pilot | The guard's NER rescan on token-blanked text flagged role titles on every item | Tokens kept in place, threshold 0.5 (ADR-12) |
| Run 1 | The Arabic head-noun rule masked the *question* ("أي شركة…"); Arabic strict comparison 5/12 | Determiner exception → 12/12 |
| Load-test pilot | NER found a name in one message but not another; two guard catches tripped the kill switch | Values found anywhere are masked everywhere; 0 severe hits since |
| Portal | A public question rated Secret from Hermes's system prompt; one session per runtime | ADR-18; per-conversation sessions (ADR-13) |
| Portal, then stress test | An agent turn looped on its own masked header until the tool limit and showed nothing (4/12 turns passed) | ADR-22, ADR-23: the model's text goes back as written; plausibility filter; final call without tools → 12/12 |
| Stress test | A value after a JSON `\n` escape in a tool result escaped every word boundary | Detectors and guard read a view with escapes blanked |
| Files-in-and-out check | Bare bids in a CSV left unmasked; Hermes's auxiliary vision tried OpenRouter; file tools left the workspace; an Arabic bidder left in clear; a false ID match tripped the kill switch | ADR-24 (seven fixes) |
| Quick evaluation | The first low-confidence rule raised Confidential memos two levels | ADR-25 corrected before release |
| Independent review | Guessable, unscoped sessions; chats sharing a session; the agent could reset the kill switch | ADR-26 |
| Level evaluation | A refused classification left the follow-up to be judged on its own words | ADR-27 |
| Second independent review | Provider keys loaded by the document reader and the portal; no way to run without provider keys | ADR-29; offline mode with simulated models (ADR-30) |
| Adversarial test | Three 500s on malformed bodies; oversized input uncapped on the local lane; fullwidth and "[at] / [dot]" e-mail addresses reached the cloud model; files beyond ten dropped; no CSRF protection or CSP on the portal | ADR-31 (every attack passes after the fixes) |
| Multi-user scenario test | A user typing "[PERSON_1]" twice tripped the kill switch for everyone; IDs spelled out digit by digit in English and Arabic reached the cloud model; a signed-in user was told the server account's name from Hermes's system prompt; a user's agent could not read back its own files | ADR-32 (36 / 36 scored scenarios, 0 leaks after the fixes) |
| Adversarial test on the multi-user build | 40 sessions at once against the new cap of 32 in flight: 8 refused at once with 429 `SH_BUSY` | ADR-34: a request over the cap waits up to 10 s for a slot (40 / 40, 64 / 64) |
| Classic page, by hand | A Chat answer listed a file another chat had written in the same minute, because files were matched by time alone | A file is attached only when one of the turn's own write steps names it (`test_a_file_is_attached_only_if_a_write_step_of_the_turn_names_it`) |
| Restarting the portal by hand | Another project's Caddy server on `*:8080` answered for the portal while it was down: the Open WebUI pipe would have sent it a user's unmasked text and the service key | The pipe checks an HMAC proof of the service key from `/api/service/hello` before sending anything (ADR-32) |
| Files made live, measured | The agent opened up to three of Anthropic's long skills for one file (16,518 input tokens in a call); a restored amount reached a workbook as text, so `=SUM` gave 0; a LibreOffice timeout left LibreOffice running | ADR-35: skill descriptions and the agent prompt (largest call 5,981 tokens, cost −39%); amounts with a currency stored as numbers; the whole process group killed |
| The browser, and reading the saved files | Open WebUI's pipe dropped every attachment (its test's fake portal had the same wrong shape); an Arabic workbook kept "68,598,000 درهم" as text; a CSV the agent wrote split each restored amount across three fields; the files-in/out runner saved the gateway key in its result files; the document reader's refusal named the server's folders by absolute path, so an answer showed the account's home folder | The pipe reads the portal's real answer and a live scenario sends a file through it; dirham amounts after the number are numbers; `.csv`/`.tsv` writes restored field by field; the key is never written and a test checks every result file; the refusal names folders relative to the project |
| Frozen-set dry run, property and contract tests, CI gate (8–9 Dec) | Ten Arabic dates with a one-letter proclitic written onto them ("و٢٩ مايو") missed by a word boundary; error bodies without OpenAI's `error.param`; 33 advisories in the locked `cryptography` and `filelock`; 19 mypy errors in the merged modules; the classifier raised 4 of the dry run's 6 Open items | Date rules accept the proclitic; `param` added; both packages upgraded; the type errors fixed; the over-raising is still open (AI_USAGE items 60–66) |

## 5.4 Interpretation and limitations

The privacy result is strong within its scope. None of the 5,256 gold values in cloud payloads
(three text sets and the attachments) appeared in what left, and no end-to-end turn leaked one.
Utility matched the unmasked baseline,
because rank tags and `<calc:>` keep comparisons and arithmetic possible over tokens. Latency is
dominated by the cloud model; the local stages take about 0.6 s at the median and 1.1–1.3 s at p95.

The limits are real, and they shape what the numbers mean:

- **Templates.** The memos come from eight templates; the held-out sets change values, not
  document types. The level set is author-labelled. The architecture's 1,000-request frozen set
  with blind reviewers is not built.
- **Precision is measured on templated memos only** (96.2%); real documents with more headings
  and boilerplate would likely be over-masked more. Over-masking costs utility, not privacy.
- **"Correct" is string presence.** No human judged fluency. Answers in both languages sometimes turn
  an apposition ("name, director") into "name *and* director"; the rewrite pass around restored
  names is not built.
- **The local lane in these runs was a stand-in.** Its latency was internet latency to Core42,
  and its content filter is a property of the stand-in, not of an on-prem model. Since ADR-36 the
  local lane can run on this laptop; the level set's re-run on it is in EVALUATION.md.
- **One laptop.** The gateway, GLiNER, Hermes, the portal and the load generator share one
  machine.
- **The providers' filters move the counts.** Foundry refused the injection document on 12
  November but not on 10 November; Core42 refused three Secret classifications on 10 November but
  none on 12 November. Both are safe outcomes of an unchanged gateway.

# 6. Deployment

**Environment.** macOS or Linux, Python 3.12, uv, about 2 GB for the GLiNER weights (CPU is
enough), and for attachments LibreOffice, ffmpeg and Tesseract with Arabic data. A Core42 key
with a `gpt-4o` deployment and an Azure AI Foundry resource with `gpt-6.1-sol` and `gpt-5.6-sol`
(which also writes local-only answers, ADR-40) are required for real answers. Optional: llama.cpp with the Qwen3.5-9B weights for
the on-device local lane (ADR-36), and clamd for the malware scan. Without the keys, `make up-offline` (ADR-30) runs the
whole stack with the two model services **simulated** by deterministic stand-ins, labelled as
such in the portal, `/readyz` and every answer; all other components are the real ones, and no
evaluation uses this mode. Hermes Agent v0.14.0 is installed at a pinned commit by
`make hermes-install`.

**Configuration.** Secrets go in `.env` (template `.env.example`, git-ignored, excluded from
Docker builds): the Core42 and Foundry keys, the runtime keys Hermes uses (`SH_GATEWAY_KEYS`),
the portal's Hermes key and the operator key (`SH_ADMIN_KEYS`). Behaviour lives in versioned
files under `config/`: the policy (levels, rule floors, labels, tools per level, limits, the kill
switch; hot-reloaded), model routes and prices, dictionaries and the allowlist. Hermes's
configuration (`deploy/hermes/config.yaml`) pins its main model and all auxiliary tasks to the
gateway.

**Execution.**

| Command | What it does |
|---|---|
| `make setup` | Creates `.venv`, installs `requirements.lock` (CPU PyTorch), and creates `.env` with random local keys |
| `make models` | Downloads GLiNER and Whisper once |
| `make hermes-install` | Installs Hermes Agent at the pinned commit from its own hash-verified lock file |
| `make up` / `make down` | Starts and stops the on-device model (if present), the gateway (:8787), Hermes API server (:8642), portal (:8080) and Open WebUI (:8090) |
| `make up-offline` | The same stack with simulated models, for a machine without provider keys |
| `make check` | Lint, types (mypy) and the offline tests |
| `make sast`, `make audit-deps`, `make sbom` | Semgrep; a CVE scan of both lock files; a CycloneDX SBOM (CI runs them with gitleaks) |
| `make test-live`, `make eval`, `make eval-attachments`, `make stress`, `make e2e-artifacts`, `make adversarial`, `make load` | Live tests and the evaluations of section 5 |
| `make clean-room`, `make evidence` | A clean-copy install and check; every evaluation in sequence |
| `make frozen-set`, `make eval-frozen-levels`, `make eval-frozen-spans`, `make eval-frozen` | Check the frozen 1,000-request set; run it for levels, spans and end to end |
| `make policy-sign`, `make policy-verify` | Sign `config/policy.json` as a data owner; list who signed it (ADR-37) |
| `make obs-up`, `make obs-down`, `make obs-check` | The observability stack (ADR-38); not yet run on this host |
| `make release-key`, `make release`, `make verify-release`, `make deploy` | Signed release manifests; rollback by checking a release out (dry run unless `APPLY=1`) |
| `make backup`, `make restore-drill` | An encrypted backup of the gateway database; a restore drill |
| `make docker` | Builds and starts the gateway container: base image pinned by digest, runtime-only lock, GLiNER and Whisper baked in, offline at runtime, non-root, read-only root file system, no Linux capabilities; since ADR-39 on an internal network behind the egress proxy (not yet built on this host) |
| `make demo-files` | Synthetic sample files for the demo |

**Reproducibility checks.** `make clean-room` copies the repository into an empty folder (no
`.env`, `var/` or `.venv`) and runs `make setup` and `make check` there: it passes, and its log is
`results/clean-room-2026-11-12.log`. A fresh `scripts/install_hermes.sh` into an empty folder
installs Hermes v0.14.0 in about 7 minutes. The CI workflow (`.github/workflows/ci.yml`) repeats
lint, mypy and the tests with coverage on every push, and adds Semgrep, gitleaks, a CVE scan and an
SBOM; a local run of that gate is `results/ci-gate-2026-12-09.log`. The gateway image builds from a runtime-only lock with the models baked in; run with Compose's hardening (non-root, read-only root, no Linux capabilities), it was ready in about 12 s and passed the English and Arabic smoke tests against the real services. That run predates ADR-39: the Compose file now puts the gateway on an internal network whose one way out is the egress proxy, and that setup has not been built on this host.

**What is containerised and what is not.** The gateway, which holds the provider keys and does
all masking, runs in the container. Hermes and the portal run on the host through `make up`.
Hermes keeps per-user state and a workspace on disk. Its tested setup is the pinned git checkout,
and a Hermes image is left for the per-user runtime design (§I, TRACEABILITY.md).

# 7. AI-assisted development

**Tools.** Claude Code (Anthropic, model Claude Opus 5.5) was used throughout. It read the
architecture and experiment code, probed the provider APIs, and wrote the gateway, portal, tests,
evaluation and load scripts, Docker files and documents. The author set the direction and made
the decisions recorded as "the user's direction" in DECISIONS.md: the stand-ins, the portal
design, the attachment scope, Hermes's own file tools and the low-confidence rule. A Claude Code
sub-agent, given only the rubric and the repository, graded the submission independently on 10
and again on 12 November. Its findings led to ADR-26, ADR-28, ADR-29 and ADR-30 and to
corrections in these documents. Sub-agents also made bounded edits (documentation corrections,
docstrings) that were diffed, linted and tested before they were kept. On 8–9 December four
sub-agents, each in its own git worktree with a written brief, built the frozen set, the releases
and backups, the document sandbox, and the CI gate with the property and contract tests; each
branch was read and the merged build linted, type-checked and tested. The demo video's narration is a
synthesized voice (ElevenLabs), and its walkthrough was recorded automatically by a Playwright
script on the running system; the video says so on its title card (`demo/README.md`).

**How generated code was validated.**

- API behaviour was probed live before a design relied on it.
- Tests cover every module and failure branch. Regression tests for the final fixes were run
  against the code with the fix removed and failed there.
- Every behaviour change was evaluated on real models against the unmasked baseline.
- A clean-room install, a fresh Hermes install and a CI workflow check reproducibility.
- ruff runs with an explicit rule set; its findings were fixed or justified in `pyproject.toml`.
- Since 9 December, mypy, Semgrep and a CVE scan of the locks gate CI as well; Hypothesis property
  tests and OpenAI-schema contract tests found three of the defects below.

Sixty-six findings in generated code are listed in AI_USAGE.md, with the test or check that now
guards each, or a note where an item was not a code defect or remains open. Some test-side errors were fixed in the tests, such as a hand-written Emirates ID
with a wrong check digit.

# 8. Limitations and future improvements

1. **The local model on the architecture's hardware** (vLLM + Qwen3.5-9B at FP8 on a GPU host).
   Classification, span detection and local answers already run on the device (ADR-36); image
   reading still uses Core42 unless a vision projector is loaded. Then re-run gates G3 and G6.
2. **Image redaction** (OCR boxes, faces, logos, stamps) so the cloud model can reason over
   redacted images, not only descriptions (FR2).
3. **A network egress pin for Hermes:** the gateway container already reaches only the provider
   hosts through the egress proxy (ADR-39); Hermes and the front ends need the same, in
   containers on the internal network (FR5, §K). Then run the Compose stack live.
4. **gVisor and a running clamd** for attachments: parsing already runs in a sandboxed worker
   outside the key-holding process; clamd needs its stream limit raised to the 50 MB upload limit.
5. **Real data for the frozen set:** the 1,000-request set exists; it needs two blind human
   reviewers, native-speaker review and level labels from data owners.
6. **Provider diversity:** Claude as a second vendor when available on the resource.
7. **A production front end:** SSO for Open WebUI (OIDC through Keycloak), per-user Hermes
   runtimes, and Open WebUI's chat history encrypted and purged with the rest (NFR7). Or the
   gateway as a model provider inside the AIN platform itself.
8. **Operations:** run the observability stack (ADR-38) live and give Alertmanager its
   receivers; a canary for releases; WAL archiving and scheduled backups; the G2–G8 gates
   automatic, with MLflow; OpenBao for keys; mypy over the four exempt modules.
9. **Arabic quality:** a dedicated Arabic OCR model for small scanned text, and the agreement
   rewrite pass around restored names.
10. **A larger adversarial corpus:** confusable-character folding in the rules (a Cyrillic "а" in a
    name is caught only by GLiNER today), HTML entities, right-to-left overrides, and fuzzing of
    the file parsers.
11. **Hidden document parts:** read Word comments and tracked changes, document properties, Excel
    comments, PDF metadata and annotations, and EXIF, so they can be masked and shown to the cloud
    model rather than dropped; and descriptions that identify a person without naming them (the
    scenario test's inference family) need a model-based check.

# 9. Individual contributions

This is a one-person project. Sultan Almansoori wrote the proposal and the architecture
document, ran the §L experiments (EXP-1, EXP-2), and directed the implementation. That covers the
model and deployment decisions, the portal design, the attachment scope, acceptance testing in
the portal (which found the agent-loop failure), the choice of the low-confidence rule, review
of the AI-written code and documents, the demo and the defence. The repository's 25+ commits are
his. The code was written with Claude Code under this direction, as section 7 and AI_USAGE.md
declare. AI_USAGE.md §3 lists, component by component, what the author can explain and change.
