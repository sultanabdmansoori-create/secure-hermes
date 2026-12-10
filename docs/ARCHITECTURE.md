# Implemented architecture (as built, 9 December 2026)

This is the system that exists in this repository, not the target architecture. Each difference
from the architecture document is traced in [TRACEABILITY.md](TRACEABILITY.md) and justified in
[DECISIONS.md](DECISIONS.md).

Rendered versions of the three diagrams (for the report and slides) are in
[`diagrams/`](diagrams/): `components.png`, `state-machine.png` and `sequence.png`, plus SVG files.
Re-render them with `make diagrams` after editing the `.mmd` sources. The rendered files still show
the 7 December build, where the device model answered Sovereign turns only; the Mermaid below
shows the local lane on the device (ADR-36).

![Components, interfaces and trust boundary](diagrams/components.png)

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
        DEV["On-device model :8089 (ADR-33, ADR-36, ADR-40)<br/>llama.cpp · Qwen3.5-9B Q4 · 3 slots<br/>Sovereign answers and content-filtered local answers;<br/>with SH_LOCAL_LANE=device the whole local lane"]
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
        P2["gpt-5.6-sol<br/>Chat Completions: cloud fallback (masked)<br/>and local-only answers in plaintext (ADR-40)"]
    end
    SAN -. "I6 loopback<br/>(SH_LOCAL_LANE=device, ADR-36)" .-> DEV
    SAN -- "I6 HTTPS api-key<br/>(default, ADR-40)" --> L1
    DOCS -- "images, scans, frames<br/>(Sovereign ones on the device)" --> L1
    SM -- "local-only answers<br/>HTTPS api-key (ADR-40)" --> P2
    SM -- "Sovereign turns, filtered<br/>local answers: no external call" --> DEV
    EG -- "I7 HTTPS api-key<br/>masked payload + contract" --> P1
    EG -. "fallback" .-> P2
```

What crosses each boundary:

| From → to | Carries | Protection |
|---|---|---|
| Browser → Open WebUI | Sign-in, the user's messages and uploads | Loopback HTTP; Open WebUI's own accounts and session; no model route but the Secure Hermes pipe (`deploy/webui/open-webui.env`, ADR-32) |
| Open WebUI → portal | The conversation, attachments, the signed-in user's id and the chat id | Portal service key (`SH_PORTAL_SERVICE_KEY`), sent only after the portal proves it holds the key (HMAC of a nonce, `/api/service/hello`); Open WebUI holds no provider, Hermes or gateway key |
| Browser → portal (classic page) | The user's messages and uploads; the chat id | Loopback HTTP; the browser never sees a key; cross-origin POSTs refused, Content-Security-Policy on every page (ADR-31) |
| Portal → Hermes, Hermes → gateway | Plaintext conversation, inside the boundary; the chat id and the signed-in user's id as system-prompt markers | Loopback; bearer keys held by the portal backend and by Hermes's environment; sessions scoped by key, user and chat; file tools confined to the user's folder (ADR-26, ADR-32); admission control (ADR-34) |
| Gateway → on-device model | Plaintext of Sovereign turns and of local-only turns a provider's content filter rejected (ADR-40); on the device lane (ADR-36, `SH_LOCAL_LANE=device`) also this turn's new content (classification and residual spans) and the whole conversation (local-only answer) | Loopback only (llama-server on 127.0.0.1:8089); never falls back to Core42 (ADR-33, ADR-36) |
| Hermes auxiliary calls → gateway | Vision, compression, titles and eight more tasks, with the session in the URL path | Same runtime key; pinned in `deploy/hermes/config.yaml` (ADR-24) |
| Gateway → Core42 | Images (transcription), except Sovereign turns' when the device model reads them (`SH_DEVICE_VISION=1`). On the Core42 lane (the default, ADR-40): plaintext of this turn's new content (classification and residual spans) | TLS, `api-key`. **Third-party processing: see ADR-6** |
| Gateway → Foundry | Masked messages with typed tokens and rank tags, the surrogate contract, policy-filtered tool definitions. No `name`, `user` or vendor fields. Since ADR-40 also the plaintext of local-only turns (Secret, kill switch, fail-closed), whole conversation, to `gpt-5.6-sol` in UAE North | TLS, `api-key`; the cloud payload is built from scratch from the masked segments after the guard; the local-only answer call is not (it is the local lane). **Third-party processing: see ADR-6, ADR-40** |
| Gateway → portal (receipts) | Content-free records plus the masked text that already left | Runtime key; the caller's own sessions only |
| Gateway → portal (thinking) | The model's reasoning summary with real values restored (ADR-21) | Runtime key, own sessions only; in memory, never audited, expires with the vault |
| Hermes → `var/workspace` | Files Hermes writes, with real values | Paths confined by the gateway (`workspace_tools`); purged after 30 days unchanged |
| Gateway → disk | Content-free rows only: levels, decisions, counts, durations, payload SHA-256, token counts, cost; a reviewer's verdict with hashes of the answer and message (§F) | `test_audit_schema_has_no_content_columns`, `test_draft_then_approve_is_audited_without_text` |
| Gateway → trace collector | One trace per turn: span attributes from an allowlist (`sh.*`, `gen_ai.*`), never text (ADR-38) | OTLP/HTTP, off unless `SH_OTEL_ENDPOINT` is set; the collector keeps the same allowlist. Built and tested offline; not run live on this host |
| Gateway container → providers | Everything the gateway sends to Foundry or Core42 | Container deployment only: an internal network whose one way out is the egress proxy's CONNECT allowlist (ADR-39). The proxy was checked live on the host; the Compose network has not been built here, and Hermes on the host is not behind it |
| Operator → gateway | Kill-switch reset; the audit chain as NDJSON for a SIEM | Operator key that no runtime holds (ADR-26, ADR-34) |
| Prometheus → gateway | Content-free counters and histograms (`/metrics`) | Loopback bind; fixed label vocabularies, no session ids or values (ADR-34) |
| Hermes document reader → gateway | The bytes of a file the agent asked to read, by path inside the allowed folders | Runtime key; the reader process holds no provider key and calls no model (ADR-29) |

## One turn through the state machine

```mermaid
stateDiagram-v2
    [*] --> RECEIVED: auth (runtime key), session = owner + runtime + chat, JSON checks
    RECEIVED --> BLOCKED: tool limit, bad JSON or messages, input over the cap (before masking), workspace path outside
    RECEIVED --> ATTACHMENTS_READ: image/file parts read locally into text
    ATTACHMENTS_READ --> SANITIZED
    RECEIVED --> SANITIZED: detect → label/rule floors → classify (device or Core42) → decide
    RECEIVED --> LOCAL_ANSWERING: sanitize timeout or vault error (next turn re-classifies all, ADR-27)
    SANITIZED --> LOCAL_ANSWERING: Secret · Sovereign · classifier/NER down · kill switch
    SANITIZED --> EGRESS_CHECKED: guard clean (or re-masked once)
    SANITIZED --> LOCAL_ANSWERING: guard hit twice or unlocatable
    EGRESS_CHECKED --> BLOCKED: input over cap (413)
    EGRESS_CHECKED --> STREAMING: first token from Foundry
    EGRESS_CHECKED --> LOCAL_ANSWERING: all routes failed before first token
    STREAMING --> DONE: restored answer streamed
    STREAMING --> FAILED: provider error after first token
    LOCAL_ANSWERING --> LOCAL_DONE
    LOCAL_ANSWERING --> BLOCKED: local model down (503)
```

Every transition writes one `request_state` row and one hash-chained `audit_event` in the same
SQLite transaction. A turn the process died in is closed at the next start as `CRASHED`, with
`interrupted_before_egress` or `interrupted_after_egress` (`audit.py`, `recover_interrupted`).

## Sequence of a masked turn

```mermaid
sequenceDiagram
    participant H as Hermes
    participant GW as Gateway
    participant V as Vault
    participant C as Local lane (device Qwen3.5-9B or Core42 gpt-4o)
    participant F as Foundry gpt-6.1-sol
    H->>GW: POST /v1/chat/completions (stream)
    GW->>GW: rules + dictionary + GLiNER on every message
    GW->>C: level + residual spans (new content)
    C-->>GW: {"level":"SENSITIVE","spans":[…]} + logprobs
    GW->>V: token_for(type, value) → [PERSON_1]…
    GW->>GW: guard: vault match + rescan
    GW->>F: masked payload + rank tags + contract
    F-->>GW: stream "[ORG_2] won … <calc: [AMOUNT_2] - [AMOUNT_1]>"
    GW->>V: reveal tokens (this session only)
    GW-->>H: stream "Oryx Gate Facilities won … AED 2,795,000"
```

## Code map

| Path | Responsibility | Lines |
|---|---|---|
| `secure_hermes/webui/` | The Open WebUI functions: the Secure Hermes pipe (models, status line, privacy receipt, thinking, files), the Sovereign toggle (ADR-32) and the review action (§F) | 1,050 |
| `secure_hermes/portal/` | Web app (`static/`: HTML, CSS, JS) and backend-for-frontend: chat, attachments, thinking and tool steps, trace, Library; the service API per user and chat; same-origin check and CSP (ADR-16, ADR-21, ADR-31, ADR-32); answer reviews | 740 (+ the page) |
| `secure_hermes/artifacts/` | `make_file`: a spec (Markdown, blocks, slides, sheets or a source file) rendered as Word, PDF (via LibreOffice), Excel (formula allowlist, computed values), PowerPoint, HTML, CSV, Markdown, JSON or text; the MCP server and its path checks (ADR-35) | 1,540 |
| `secure_hermes/attachments/` | Document service: type detection, extractors, labels, local vision, LibreOffice/ffmpeg/Whisper; the MCP reader, which posts files to the gateway (ADR-17, ADR-29); parsing in an isolated worker with limits (`isolation.py`, `worker.py`, `parse.py`), the clamd scan (`scanner.py`) and queued uploads (`jobs.py`) | 3,490 |
| `secure_hermes/sanitizer/` | Segmentation, rules (checksums, money cells, Arabic names, evasive layouts), dictionaries, NER, plausibility filter, the strict profile's quasi-identifiers (`quasi.py`, ADR-37), pipeline | 1,680 |
| `secure_hermes/gateway.py` | State machine (`prepare` in named steps), guard loop, kill switch, tool authorisation by level and per-user folders, lanes, the cloud stream (`_CloudStream`), receipts, thinking | 1,130 |
| `secure_hermes/app.py` | HTTP endpoints in route groups, JSON validation and typed errors, SSE rendering, `/metrics` and the audit export, answer reviews, composition root, retention loop | 810 |
| `secure_hermes/admission.py`, `metrics.py` | In-flight cap and per-principal rate limit; Prometheus registry (ADR-34, ADR-38) | 390 |
| `secure_hermes/sessions.py` | Key-scoped, per-user, per-chat session ids (ADR-26, ADR-32) | 120 |
| `secure_hermes/device_model.py` | Client for the on-device model (llama-server): Sovereign answers (ADR-33) and, on the device lane, classification, residual spans, the residual-risk check and local-only answers (ADR-36) | 220 |
| `secure_hermes/local_model.py` | Core42 client, the one holder of its key: assess (level, spans, log-prob distribution), answer, and the call image reading uses | 380 |
| `secure_hermes/offline.py` | **Simulated** Core42 and Foundry for `SH_OFFLINE=1` (ADR-30); never used by an evaluation | 120 |
| `secure_hermes/egress.py` | Foundry client: two transports, retries, fallback | 400 |
| `secure_hermes/guard.py` | Egress guard, two stages | 160 |
| `secure_hermes/vault.py` | Session vault, echo memory, the user's view (system-only tokens withheld, ADR-32) and store | 280 |
| `secure_hermes/masking.py`, `restore.py` | Tokens, rank tags, restoration, `<calc:>` | 540 |
| `secure_hermes/policy.py`, `audit.py`, `config.py`, `retention.py`, `textnorm.py`, `levels.py` | Policy and its signatures (ADR-37), persistence, crash recovery and reviews, configuration, retention (with the Hermes and Open WebUI purge), normalisation | 1,390 |
| `secure_hermes/tracing.py` | One OpenTelemetry trace per turn, attributes from an allowlist (ADR-38) | 300 |
| `secure_hermes/egress_proxy.py` | The forward proxy: CONNECT to allowlisted hosts only (ADR-39) | 260 |
| `secure_hermes/release.py`, `backup.py` | Signed release manifests and rollback; encrypted backups and the restore drill | 970 |

Total: about 16,000 lines of Python in the package (plus the portal's page), 9,600 lines of tests
and 8,000 lines of evaluation, stress, adversarial, scenario, end-to-end, load and operations scripts, all
formatted with `ruff format`. Every public module, class and function has a docstring, and no
function exceeds a cyclomatic complexity of 15 (both enforced by ruff in CI). The HTTP layer is split into route groups (`app.py`: health, sessions,
documents, operator, chat) and the sanitizer into one method per step of §D (detect, floors,
classify, decide, mask).
