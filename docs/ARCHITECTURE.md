# Implemented architecture (as built, 7 December 2026)

This is the system that exists in this repository, not the target architecture. Each difference
from the architecture document is traced in [TRACEABILITY.md](TRACEABILITY.md) and justified in
[DECISIONS.md](DECISIONS.md).

Rendered versions of the three diagrams (for the report and slides) are in
[`diagrams/`](diagrams/): `components.png`, `state-machine.png` and `sequence.png`, plus SVG files.
Re-render them with `make diagrams` after editing the `.mmd` sources.

![Components, interfaces and trust boundary](diagrams/components.png)

## Components and trust boundary

```mermaid
flowchart LR
    subgraph ORG["Trust boundary: organisation host (one laptop in this build)"]
        W([Users, browser]) -- "I1 sign-in · chats per user" --> OW["Open WebUI :8090 (ADR-32)<br/>accounts · roles · chats<br/>Secure Hermes pipe + Sovereign toggle<br/>every other model route off<br/>no provider key"]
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
        DEV["On-device model :8089 (ADR-33)<br/>llama.cpp · Qwen3.5-9B Q4<br/>Sovereign turns only"]
        subgraph GW["Secure Hermes gateway: one FastAPI process (ADR-8)"]
            SES["sessions.py<br/>session = key owner + runtime + chat"]
            ADM["admission.py<br/>32 in flight · 120 calls/min/user<br/>429 + Retry-After"]
            SM["gateway.py<br/>request state machine<br/>tool authorisation · kill switch"]
            DOCS["attachments/ (sh-docs)<br/>PDF · Office · e-mail · DB · archives<br/>labels · LibreOffice · Whisper"]
            SAN["sanitizer/<br/>rules · money cells · dictionaries<br/>Arabic names · GLiNER (CPU)"]
            POL["policy.py<br/>config/policy.json (hot reload)"]
            V[("vault.py<br/>per-session AES-256-GCM<br/>in memory, 24 h TTL")]
            G["guard.py<br/>vault match + rescan"]
            EG["egress.py<br/>retries · route fallback"]
            R["restore.py<br/>tokens · calc · streaming"]
            A[("audit.py: SQLite<br/>content-free, hash chain")]
            RET["retention.py<br/>vaults + uploads 24 h<br/>audit 30 d"]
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
    subgraph C42["Core42 UAE: local-lane stand-in"]
        L1["gpt-4o · receives plaintext (ADR-6)<br/>level + residual spans + log-probs<br/>image transcription (vision)"]
        L2["gpt-5.1<br/>local-only / sovereign answers"]
    end
    subgraph AZ["Azure AI Foundry: cloud lane"]
        P1["gpt-6.1-sol · Responses API<br/>receives masked text only (ADR-7)"]
        P2["gpt-5.6-sol<br/>Chat Completions"]
    end
    SAN -- "I6 HTTPS api-key" --> L1
    DOCS -- "images, scans, frames<br/>(through the local-model client)" --> L1
    SM -- "local-only lane" --> L2
    SM -- "Sovereign turns:<br/>no external call" --> DEV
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
| Gateway → on-device model | Plaintext of Sovereign turns | Loopback only (llama-server on 127.0.0.1:8089); never falls back to Core42 (ADR-33) |
| Hermes auxiliary calls → gateway | Vision, compression, titles and eight more tasks, with the session in the URL path | Same runtime key; pinned in `deploy/hermes/config.yaml` (ADR-24) |
| Gateway → Core42 | Plaintext of this turn's new content (classification), images (transcription), or the whole conversation (local-only answer) | TLS, `api-key`. **Third-party processing: see ADR-6** |
| Gateway → Foundry | Masked messages with typed tokens and rank tags, the surrogate contract, policy-filtered tool definitions. No `name`, `user` or vendor fields | TLS, `api-key`; built from scratch from the masked segments after the guard |
| Gateway → portal (receipts) | Content-free records plus the masked text that already left | Runtime key; the caller's own sessions only |
| Gateway → portal (thinking) | The model's reasoning summary with real values restored (ADR-21) | Runtime key, own sessions only; in memory, never audited, expires with the vault |
| Hermes → `var/workspace` | Files Hermes writes, with real values | Paths confined by the gateway (`workspace_tools`); purged after 30 days unchanged |
| Gateway → disk | Content-free rows only: levels, decisions, counts, durations, payload SHA-256, token counts, cost | `test_audit_schema_has_no_content_columns` |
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
    RECEIVED --> SANITIZED: detect → label/rule floors → classify (Core42) → decide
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
SQLite transaction.

## Sequence of a masked turn

```mermaid
sequenceDiagram
    participant H as Hermes
    participant GW as Gateway
    participant V as Vault
    participant C as Core42 gpt-4o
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
| `secure_hermes/webui/` | The Open WebUI functions: the Secure Hermes pipe (models, status line, privacy receipt, thinking, files) and the Sovereign toggle (ADR-32) | 650 |
| `secure_hermes/portal/` | Web app (`static/`: HTML, CSS, JS) and backend-for-frontend: chat, attachments, thinking and tool steps, trace, Library; the service API per user and chat; same-origin check and CSP (ADR-16, ADR-21, ADR-31, ADR-32) | 650 (+ the page) |
| `secure_hermes/artifacts/` | `make_file`: a spec (Markdown, blocks, slides, sheets or a source file) rendered as Word, PDF (via LibreOffice), Excel (formula allowlist, computed values), PowerPoint, HTML, CSV, Markdown, JSON or text; the MCP server and its path checks (ADR-35) | 1,500 |
| `secure_hermes/attachments/` | Document service: type detection, extractors, labels, local vision, LibreOffice/ffmpeg/Whisper; the MCP reader, which posts files to the gateway (ADR-17, ADR-29) | 2,010 |
| `secure_hermes/sanitizer/` | Segmentation, rules (checksums, money cells, Arabic names, evasive layouts), dictionaries, NER, plausibility filter, pipeline | 1,350 |
| `secure_hermes/gateway.py` | State machine (`prepare` in named steps), guard loop, kill switch, tool authorisation and per-user folders, lanes, the cloud stream (`_CloudStream`), receipts, thinking | 1,030 |
| `secure_hermes/app.py` | HTTP endpoints in route groups, JSON validation and typed errors, SSE rendering, `/metrics` and the audit export, composition root, retention loop | 670 |
| `secure_hermes/admission.py`, `metrics.py` | In-flight cap and per-principal rate limit; Prometheus registry (ADR-34) | 320 |
| `secure_hermes/sessions.py` | Key-scoped, per-user, per-chat session ids (ADR-26, ADR-32) | 120 |
| `secure_hermes/device_model.py` | Client for the on-device model (llama-server) that answers Sovereign turns (ADR-33) | 105 |
| `secure_hermes/local_model.py` | Core42 client, the one holder of its key: assess (level, spans, log-prob distribution), answer, and the call image reading uses | 300 |
| `secure_hermes/offline.py` | **Simulated** Core42 and Foundry for `SH_OFFLINE=1` (ADR-30); never used by an evaluation | 110 |
| `secure_hermes/egress.py` | Foundry client: two transports, retries, fallback | 400 |
| `secure_hermes/guard.py` | Egress guard, two stages | 150 |
| `secure_hermes/vault.py` | Session vault, echo memory, the user's view (system-only tokens withheld, ADR-32) and store | 280 |
| `secure_hermes/masking.py`, `restore.py` | Tokens, rank tags, restoration, `<calc:>` | 480 |
| `secure_hermes/policy.py`, `audit.py`, `config.py`, `retention.py`, `textnorm.py`, `levels.py` | Policy, persistence, configuration, retention, normalisation | 780 |

Total: about 11,300 lines of Python in the package (plus the portal's page), 6,200 lines of tests
and 6,500 lines of evaluation, stress, adversarial, scenario, end-to-end, load and operations scripts, all
formatted with `ruff format`. Every public module, class and function has a docstring, and no
function exceeds a cyclomatic complexity of 15 (both enforced by ruff in CI). The HTTP layer is split into route groups (`app.py`: health, sessions,
documents, operator, chat) and the sanitizer into one method per step of §D (detect, floors,
classify, decide, mask).
