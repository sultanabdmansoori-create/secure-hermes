# Implemented architecture (as built, 11 December 2026)

This is the system that exists in this repository and runs on the build host, not the target
architecture. Each difference from the architecture document is traced in
[TRACEABILITY.md](TRACEABILITY.md) and justified in [DECISIONS.md](DECISIONS.md).

## The deployed system

![Final architecture of the deployed system](diagrams/architecture.png)

The figure shows the system as it runs. It is laid out by hand in
`docs/diagrams/architecture.py` (`make diagrams` writes `diagrams/architecture.svg` and `.png`)
and checked against the ports, processes and routes of the running stack. It is not the
proposal's diagram: the proposal has twelve services on a GPU host and two SaaS model APIs; what
runs is below.

| Where | What runs | How it is started | Health |
|---|---|---|---|
| Build host: MacBook Pro, Apple M4 Max, 36 GB, macOS, every listener on 127.0.0.1 | Gateway :8787 (one FastAPI process); Hermes Agent API server :8642 with its two MCP servers; portal :8080; Open WebUI :8090; llama-server :8089 with Qwen3.5-9B | `make up` (`scripts/up.sh`), each as a host process with a pid file under `var/run`; `make down` stops them | `/healthz`, `/readyz` (per-dependency checks), `/api/health` on the portal; `scripts/up.sh` waits for each |
| The same host, Docker | The observability stack: OpenTelemetry Collector :4318, Tempo, Loki, Prometheus :9090 (18 alert rules), Alertmanager :9093, blackbox exporter, Grafana :3000 | `make obs-up` (`docker-compose.observability.yml`, images pinned by digest) | `make obs-verify` (14 checks) |
| The same host, Docker (the container option for the gateway) | `sh-gateway` on an internal network with no route out, and `egress-proxy`, which publishes 127.0.0.1:8787 and is the gateway's only way to the two provider hosts and the device model | `make docker` (`docker-compose.yml`, `Dockerfile`) | image `HEALTHCHECK` on `/healthz`; the proxy starts when the gateway is healthy; `make isolation-check ARGS=--real` (28 checks) |
| Core42, UAE (managed) | `gpt-4o`: classification, residual spans, image reading | the organisation's Core42 resource | `/readyz` `local_model` |
| Azure AI Foundry, UAE North (managed) | `gpt-6.1-sol` and `gpt-5.6-sol`: the cloud lane (masked); `gpt-5.6-sol`: local answers of Secret turns (plaintext) | the organisation's Foundry resource | cloud time-to-first-token and error metrics; blackbox probe |
| GitHub Actions | The build gate on every push (lint, types, Compose validity, tests with a coverage floor, Semgrep, gitleaks, CVE scan, SBOM) | `.github/workflows/ci.yml` | the run on each commit |

State is on the host's disk under `var/` and is never committed: the content-free audit database
(`var/dev.db`), uploads (24 h), the agent's workspace (30 days), encrypted backups (daily, newest
14), signed release manifests, keys (mode 0600) and Open WebUI's own database. The token vault is
in memory only.

The three Mermaid diagrams below are also rendered in [`diagrams/`](diagrams/)
(`components`, `state-machine`, `sequence`, as PNG and SVG; `make diagrams` re-renders them from
the `.mmd` sources, which are these blocks).

## Components and trust boundary

```mermaid
flowchart LR
    subgraph ORG["Trust boundary: organisation host (one laptop in this build)"]
        W([Users, browser]) -- "I1 sign-in · chats per user" --> OW["Open WebUI :8090 (ADR-32)<br/>accounts · roles · chats<br/>Secure Hermes pipe + Sovereign toggle<br/>+ review action (§F)<br/>every other model route off<br/>no provider key"]
        OW -- "service API: user + chat<br/>service key" --> P
        U([User, browser]) -- "I1 HTTP + SSE<br/>classic single-user page" --> P["sh-portal :8080<br/>classic page + service API<br/>sessions per user and chat<br/>holds the Hermes and runtime keys<br/>no provider key (ADR-29)"]
        P -- "I3 OpenAI Chat Completions<br/>system prompt carries [[SH-CONV:id]]<br/>and [[SH-USER:id]]" --> H["Hermes Agent v0.14 API server :8642<br/>(or Hermes CLI / web UI)<br/>isolated HERMES_HOME · file tools on<br/>terminal, web, code execution off"]
        P -- "I2 upload: POST /v1/documents" --> DOCS
        P -. "receipts (content-free + masked text that left)<br/>thinking (restored reasoning)<br/>own sessions only" .-> GW
        H -- "I4 main calls: /v1 ?sh_session=RUNTIME<br/>auxiliary calls (vision, compression, titles…):<br/>/s/RUNTIME/v1 · Bearer runtime key" --> GW
        H -- "MCP stdio: read_document" --> MCP["MCP secure_docs<br/>checks the path, reads the bytes<br/>var/uploads, var/workspace<br/>(SH_DOC_ROOTS to widen)<br/>no provider key"]
        MCP -- "I2 POST /v1/documents<br/>runtime key (ADR-29)" --> DOCS
        H -- "write_file · patch · read_file<br/>(paths confined by the gateway)" --> WS[("var/workspace<br/>files Hermes writes:<br/>Markdown · CSV · HTML · JSON<br/>Word · PDF · Excel · PowerPoint<br/>users/id/ per signed-in user<br/>purged after 30 days")]
        H -- "MCP stdio: make_file<br/>(arguments restored, paths<br/>confined by the gateway)" --> MF["MCP secure_files (ADR-35)<br/>renders docx · pdf · xlsx · pptx · html<br/>LibreOffice headless, no network<br/>no terminal, no code execution"]
        MF --> WS
        WS -. "Library" .-> P
        OP([Operator, Prometheus,<br/>SIEM forwarder]) -. "admin key: kill-switch reset,<br/>audit export · /metrics (ADR-34)" .-> GW
        DEV["On-device model :8089 (ADR-33, ADR-36, ADR-41)<br/>llama.cpp · Qwen3.5-9B Q4 · 3 slots<br/>Sovereign turns, fail-closed turns and local answers<br/>gpt-5.6-sol does not give;<br/>with SH_LOCAL_LANE=device the whole local lane"]
        subgraph GW["Secure Hermes gateway: one FastAPI process (ADR-8)"]
            SES["sessions.py<br/>session = key owner + runtime + chat"]
            ADM["admission.py<br/>32 in flight · 120 calls/min/user<br/>429 + Retry-After"]
            SM["gateway.py<br/>request state machine<br/>tool authorisation · kill switch"]
            DOCS["attachments/ (sh-docs)<br/>PDF · Office · e-mail · DB · archives<br/>labels · LibreOffice · Whisper<br/>parsed in a sandboxed worker · clamd scan"]
            SAN["sanitizer/<br/>rules · money cells · dictionaries<br/>Arabic names · GLiNER (CPU)"]
            POL["policy.py<br/>config/policy.json (hot reload)<br/>signed by data owners (ADR-37)"]
            V[("vault.py<br/>per-session AES-256-GCM<br/>in memory, 24 h TTL")]
            G["guard.py<br/>vault match + rescan"]
            EG["egress.py<br/>retries · route fallback"]
            R["restore.py<br/>tokens · calc · streaming"]
            A[("audit.py: SQLite<br/>content-free, hash chain")]
            RET["retention.py<br/>vaults + uploads 24 h<br/>audit 30 d<br/>Hermes + Open WebUI history 30 d idle"]
            SES --> ADM --> SM
            SM --> DOCS
            SM --> SAN --> POL
            SAN <--> V
            SM --> G --> EG
            EG --> R
            R <--> V
            SM -.-> A
            RET -.-> V
        end
    end
    subgraph C42["Core42 UAE: local-lane stand-in (ADR-6)"]
        L1["gpt-4o · receives plaintext<br/>image transcription (vision, without the device projector)<br/>level + residual spans + log-probs<br/>(Core42 lane only)"]
    end
    subgraph AZ["Azure AI Foundry (UAE North): cloud lane and local answers"]
        P1["gpt-6.1-sol · Responses API<br/>receives masked text only (ADR-7)"]
        P2["gpt-5.6-sol<br/>Chat Completions: cloud fallback (masked)<br/>and local answers of Secret turns<br/>in plaintext (ADR-40, ADR-41)"]
    end
    SAN -. "I6 loopback<br/>(SH_LOCAL_LANE=device, ADR-36)" .-> DEV
    SAN -- "I6 HTTPS api-key<br/>(default, ADR-40)" --> L1
    DOCS -- "images, scans, frames<br/>(those of Sovereign turns and uploads: on the device)" --> L1
    SM -- "local answers of Secret turns<br/>HTTPS api-key (ADR-40)" --> P2
    SM -- "Sovereign and fail-closed turns,<br/>local-answer fallback: no external call" --> DEV
    EG -- "I7 HTTPS api-key<br/>masked payload + contract" --> P1
    EG -. "fallback" .-> P2
```

What crosses each boundary:

| From → to | Carries | Protection |
|---|---|---|
| Browser → Open WebUI | Sign-in, the user's messages and uploads | Loopback HTTP; Open WebUI's own accounts and session; no model route but the Secure Hermes pipe (`deploy/webui/open-webui.env`, ADR-32) |
| Open WebUI → portal | The conversation, attachments, the signed-in user's id and the chat id | Portal service key (`SH_PORTAL_SERVICE_KEY`), sent only after the portal proves it holds the key (HMAC of a nonce, `/api/service/hello`); Open WebUI holds no provider, Hermes or gateway key |
| Browser → portal (classic page) | The user's messages and uploads; the chat id | Loopback HTTP; the browser never sees a key; cross-origin POSTs refused, Content-Security-Policy on every page (ADR-31); requests for any Host but a loopback name refused, against DNS rebinding (ADR-41) |
| Portal → Hermes, Hermes → gateway | Plaintext conversation, inside the boundary; the chat id and the signed-in user's id as system-prompt markers | Loopback; bearer keys held by the portal backend and by Hermes's environment; sessions scoped by key, user and chat; file tools confined to the user's folder (ADR-26, ADR-32); admission control (ADR-34) |
| Gateway → on-device model | Plaintext of Sovereign turns, of turns that fail closed (a classifier, detector, sanitizer or guard failure, the kill switch, the cloud lane down) and of local answers `gpt-5.6-sol` filtered or failed (ADR-41); on the device lane (ADR-36, `SH_LOCAL_LANE=device`) also this turn's new content (classification and residual spans) and the whole conversation (local-only answer) | Loopback only (llama-server on 127.0.0.1:8089); never falls back to Core42 (ADR-33, ADR-36) |
| Hermes auxiliary calls → gateway | Vision, compression, titles and eight more tasks, with the session in the URL path | Same runtime key; pinned in `deploy/hermes/config.yaml` (ADR-24) |
| Gateway → Core42 | Images (transcription), except those of a Sovereign turn and files attached while the Sovereign switch is on, which are read on this machine (by the device model with `SH_DEVICE_VISION=1`, else by local OCR). A file attached before the switch was turned on has already been read. On the Core42 lane (the default, ADR-40): plaintext of this turn's new content (classification and residual spans) | TLS, `api-key`. **Third-party processing: see ADR-6** |
| Gateway → Foundry | Masked messages with typed tokens and rank tags, the surrogate contract, policy-filtered tool definitions. No `name`, `user` or vendor fields. Since ADR-40 also the plaintext of the turns the policy routes local (Secret), whole conversation, to `gpt-5.6-sol` in UAE North. A turn that is local because a safeguard failed never goes there (ADR-41) | TLS, `api-key`; the cloud payload is built from scratch from the masked segments after the guard; the local-only answer call is not (it is the local lane). **Third-party processing: see ADR-6, ADR-40** |
| Gateway → portal (receipts) | Content-free records plus the masked text that already left | Runtime key; the caller's own sessions only |
| Gateway → portal (thinking) | The model's reasoning summary with real values restored (ADR-21) | Runtime key, own sessions only; in memory, never audited, expires with the vault |
| Hermes → `var/workspace` | Files Hermes writes, with real values | Paths confined by the gateway (`workspace_tools`); purged after 30 days unchanged |
| Gateway → disk | Content-free rows only: levels, decisions, counts, durations, payload SHA-256, token counts, cost; a reviewer's verdict with hashes of the answer and message (§F) | `test_audit_schema_has_no_content_columns`, `test_draft_then_approve_is_audited_without_text` |
| Gateway → trace collector | One trace per turn: span attributes from an allowlist (`sh.*`, `gen_ai.*`), never text (ADR-38) | OTLP/HTTP, off unless `SH_OTEL_ENDPOINT` is set; the collector keeps the same allowlist. Run live on this host: `make obs-verify`, 14 / 14 (EVALUATION §7d) |
| Gateway container → providers | Everything the gateway sends to Foundry or Core42 | Container deployment only: an internal network whose one way out is the egress proxy's CONNECT allowlist (ADR-39). Run live on this host with the built gateway image: `make isolation-check ARGS=--real`, 28 / 28 (EVALUATION §7d). Hermes, the portal and Open WebUI on the host are not behind it |
| Operator → gateway | Kill-switch reset (a trip holds across restarts until it); the audit chain as NDJSON for a SIEM | Operator key that no runtime holds (ADR-26, ADR-34, ADR-41) |
| Prometheus → gateway | Content-free counters and histograms (`/metrics`) | Loopback bind; fixed label vocabularies, no session ids or values (ADR-34) |
| Hermes document reader → gateway | The bytes of a file the agent asked to read, by path inside the allowed folders | Runtime key; the reader process holds no provider key and calls no model (ADR-29) |

## One turn through the state machine

```mermaid
stateDiagram-v2
    [*] --> RECEIVED: auth (runtime key), session = owner + runtime + chat, admission, body size and JSON checks
    RECEIVED --> BLOCKED: tool limit, bad messages, input over the cap (before masking), workspace path outside
    RECEIVED --> ATTACHMENTS_READ: image/file parts read locally into text
    ATTACHMENTS_READ --> SANITIZED
    RECEIVED --> SANITIZED: detect → label/rule floors → classify (Core42, or the device) → decide
    RECEIVED --> LOCAL_ANSWERING: sanitize timeout or vault error (next turn re-classifies all, ADR-27)
    SANITIZED --> LOCAL_ANSWERING: Secret (routed) · Sovereign · classifier/NER down or unsure · kill switch (fail closed)
    SANITIZED --> EGRESS_CHECKED: guard clean (or re-masked once)
    SANITIZED --> LOCAL_ANSWERING: guard hit twice, unlocatable, or over its budget (fail closed)
    EGRESS_CHECKED --> BLOCKED: input over cap (413)
    EGRESS_CHECKED --> STREAMING: first token from Foundry
    EGRESS_CHECKED --> LOCAL_ANSWERING: all routes failed before first token (fail closed)
    STREAMING --> DONE: restored answer streamed
    STREAMING --> FAILED: provider error, cut-off stream or client gone after first token
    LOCAL_ANSWERING --> LOCAL_DONE: routed turn → answer model, else device · Sovereign or fail-closed turn → device only
    LOCAL_ANSWERING --> BLOCKED: no model that may answer is up (503)
    RECEIVED --> FAILED: unexpected error in any state (500 SH_INTERNAL)
```

Every transition writes one `request_state` row and one hash-chained `audit_event` in the same
SQLite transaction. A turn the process died in is closed at the next start as `CRASHED`, with
`interrupted_before_egress` or `interrupted_after_egress` (`audit.py`, `recover_interrupted`), and
a turn a bug interrupted ends `FAILED` with `internal_error`: no request stays open.

A turn in `LOCAL_ANSWERING` is answered by the most private model that may answer it
(`Gateway._local_answer`, ADR-41). A turn the policy's level routing sent local (a Secret the
classifier or a label chose, and the Secret gate) goes to the configured answer model, and to the
on-device model if that one filters or fails. A Sovereign turn goes to the on-device model only. A turn that is local because a safeguard failed or was unsure (including a level raised to Secret
out of doubt), or while either kill switch is engaged, goes to the on-device model only, because the configured answer model sits at the cloud provider the
safeguard was protecting the text from; with no device model it ends `BLOCKED` with 503.

## Sequence of a masked turn

```mermaid
sequenceDiagram
    participant H as Hermes
    participant GW as Gateway
    participant V as Vault
    participant C as Local lane (Core42 gpt-4o, or the device Qwen3.5-9B)
    participant F as Foundry gpt-6.1-sol
    H->>GW: POST /v1/chat/completions (stream)
    GW->>GW: rules + dictionary + GLiNER on every message
    GW->>C: level + residual spans (new content)
    C-->>GW: {"level":"SENSITIVE","spans":[…]} + logprobs
    GW->>V: token_for(type, value) → [PERSON_1]…
    GW->>GW: guard on a worker thread: vault match + rescan
    GW->>F: masked payload + rank tags + contract
    F-->>GW: stream "[ORG_2] won … <calc: [AMOUNT_2] - [AMOUNT_1]>"
    GW->>V: reveal tokens (this session only)
    GW-->>H: stream "Oryx Gate Facilities won … AED 2,795,000"
```

## Capacity and scaling

What limits the deployed system, what was measured, and how each part would be scaled. The
numbers are from the build host; EVALUATION.md §4 (latency, sustained load, resource use), §5 (agent turns at concurrency 4) and §6b (40 sessions at once) have the runs.

| Part | Limit in this build | Measured | To scale it |
|---|---|---|---|
| Gateway (one process, asyncio) | 32 requests in flight and 120 model calls a minute per user, from `config/policy.json`; over them 429 with `Retry-After`, never a queue that grows | 20 sessions at 1 request/s for 30 minutes without an error; a 40-session burst served by waiting for slots | The gateway holds two kinds of state. The audit database is SQLite on local disk: move it to PostgreSQL (the architecture's store; `audit.py` is the only module that writes SQL). The token vault and the admission counters are in memory: run replicas behind a load balancer with session affinity on `X-SH-Session`, or move the vault to a shared encrypted store (the architecture's `sh-vault`). Neither is built |
| Detection (GLiNER on CPU, one model, a lock) | One inference at a time; text is windowed; results cached per text | part of the local stages, p95 about 1 s a turn | The architecture's `ner-svc`: the detector behind an HTTP interface with a GPU and batching; `sanitizer/ner.py` is the only caller |
| Egress guard | Runs on a worker thread within the 8 s sanitize budget, so one long turn does not stall other streams (ADR-41) | — | With the detector |
| Local lane (Core42 `gpt-4o`) | One classification call a turn, 6 s timeout, the provider's rate limit | p50 0.7 s | The provider's quota; or the on-device lane on a GPU host |
| On-device model (llama-server, 3 slots) | 3 requests at once, 2 for answers; 40,960 tokens each | a near-cap prompt 50–61 s on the laptop; images 25–40 s | The architecture's vLLM on an L40S (continuous batching); `SH_DEVICE_MODEL_URL` already accepts any OpenAI-compatible server |
| Cloud lane (Foundry) | The deployment's tokens-per-minute quota; retries and a second route before the first token | p95 3–5 s a turn end to end | Quota, or a second resource as the second route |
| Document service | One sandboxed worker process a document, 120 s and 4 GB each; the asynchronous upload has its own queue and workers | 288 attachments evaluated at 4 at once | More workers on more cores; the queue table is already separate (`documents.db`) |
| Hermes Agent, portal, Open WebUI | One process each, shared by all users, with per-user sessions and folders | 36 agent turns at 4 at once | The architecture's one runtime container per user is not built |

The first limit a growing load meets is the in-flight cap, by design: it is set where the laptop's
detection and the providers' latency still give every admitted request its p95. Raising it without
adding detector capacity trades refusals for slow answers.

## Code map

| Path | Responsibility | Lines |
|---|---|---|
| `secure_hermes/webui/` | The Open WebUI functions: the Secure Hermes pipe (models, status line, privacy receipt, thinking, files), the Sovereign toggle (ADR-32) and the review action (§F) | 1,070 |
| `secure_hermes/portal/` | Web app (`static/`: HTML, CSS, JS) and backend-for-frontend: chat, attachments, thinking and tool steps, trace, Library; the service API per user and chat; same-origin check and CSP (ADR-16, ADR-21, ADR-31, ADR-32); answer reviews | 770 (+ the page) |
| `secure_hermes/artifacts/` | `make_file`: a spec (Markdown, blocks, slides, sheets or a source file) rendered as Word, PDF (via LibreOffice), Excel (formula allowlist, computed values), PowerPoint, HTML, CSV, Markdown, JSON or text; the MCP server and its path checks (ADR-35) | 1,540 |
| `secure_hermes/attachments/` | Document service: type detection, extractors, labels, local vision, LibreOffice/ffmpeg/Whisper; the MCP reader, which posts files to the gateway (ADR-17, ADR-29); parsing in an isolated worker with limits (`isolation.py`, `worker.py`, `parse.py`), the clamd scan (`scanner.py`) and queued uploads (`jobs.py`) | 3,490 |
| `secure_hermes/sanitizer/` | Segmentation, rules (checksums, money cells, Arabic names, evasive layouts), dictionaries, NER, plausibility filter, the strict profile's quasi-identifiers (`quasi.py`, ADR-37), pipeline | 1,680 |
| `secure_hermes/gateway.py` | State machine (`prepare` in named steps), guard loop, kill switch, tool authorisation by level and per-user folders, lanes, the cloud stream (`_CloudStream`), receipts, thinking | 1,240 |
| `secure_hermes/app.py` | HTTP endpoints in route groups, JSON validation and typed errors, SSE rendering, `/metrics` and the audit export, answer reviews, composition root, retention loop | 890 |
| `secure_hermes/admission.py`, `metrics.py` | In-flight cap and per-principal rate limit; Prometheus registry (ADR-34, ADR-38) | 410 |
| `secure_hermes/sessions.py` | Key-scoped, per-user, per-chat session ids (ADR-26, ADR-32) | 120 |
| `secure_hermes/device_model.py` | Client for the on-device model (llama-server): Sovereign answers (ADR-33), fail-closed turns and the local-answer fallback (ADR-41) and, on the device lane, classification, residual spans, the residual-risk check and local-only answers (ADR-36) | 230 |
| `secure_hermes/local_model.py` | Local-lane client (Core42, and the Foundry deployment that writes local answers, ADR-40): assess (level, spans, log-prob distribution), answer, and the call image reading uses | 410 |
| `secure_hermes/offline.py` | **Simulated** Core42 and Foundry for `SH_OFFLINE=1` (ADR-30); never used by an evaluation | 120 |
| `secure_hermes/egress.py` | Foundry client: two transports, retries, fallback | 420 |
| `secure_hermes/guard.py` | Egress guard, two stages | 160 |
| `secure_hermes/vault.py` | Session vault, echo memory, the user's view (system-only tokens withheld, ADR-32) and store | 280 |
| `secure_hermes/masking.py`, `restore.py` | Tokens, rank tags, restoration, `<calc:>` | 540 |
| `secure_hermes/policy.py`, `audit.py`, `config.py`, `retention.py`, `textnorm.py`, `levels.py` | Policy and its signatures (ADR-37), persistence, crash recovery and reviews, configuration, retention (with the Hermes and Open WebUI purge), normalisation | 1,430 |
| `secure_hermes/tracing.py`, `logship.py` | One OpenTelemetry trace per turn, attributes from an allowlist; the processes' content-free log records over OTLP (ADR-38) | 370 |
| `secure_hermes/egress_proxy.py` | The forward proxy: CONNECT to allowlisted hosts only (ADR-39) | 260 |
| `secure_hermes/release.py`, `backup.py` | Signed release manifests and rollback; encrypted backups and the restore drill | 970 |

Total: about 16,900 lines of Python in 59 files in the package (plus the portal's page), 11,400
lines of tests and 9,700 lines of evaluation, stress, adversarial, scenario, end-to-end, load and
operations scripts, all formatted with `ruff format`. Every public module, class and function has
a docstring, no function exceeds a cyclomatic complexity of 15 (both enforced by ruff in CI), and
mypy checks all 59 files with no module exempt. The HTTP layer is split into route groups (`app.py`: health, sessions,
documents, operator, chat) and the sanitizer into one method per step of §D (detect, floors,
classify, decide, mask).

Known structural debts, left as they are: `gateway.py` (1,350 lines) holds the whole request
state machine and the tool rules in one module; a loop that reads the `data:` lines of an event
stream is written four times (`egress.py`, `portal/app.py` and the two Open WebUI functions,
which must each be a single self-contained file because Open WebUI stores a function as one
source text); and LibreOffice is started from two places (`artifacts/render.py` to write PDFs,
`attachments/convert.py` to read legacy formats), the first with a shared, warmed profile behind a lock, the second with a throw-away profile per file.
