# Implemented architecture (as built, 10 November 2026)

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
        U([User, browser]) -- "I1 HTTP + SSE<br/>chat id per conversation" --> P["sh-portal :8080<br/>AIN Assistant UI/UX<br/>chat · files · thinking · trace · Library<br/>holds the Hermes and gateway keys"]
        P -- "I3 OpenAI Chat Completions<br/>system prompt carries [[SH-CONV:id]]" --> H["Hermes Agent v0.14 API server :8642<br/>(or Hermes CLI / web UI)<br/>isolated HERMES_HOME · file tools on<br/>terminal, web, code execution off"]
        P -- "I2 upload: POST /v1/documents" --> DOCS
        P -. "receipts (content-free + masked text that left)<br/>thinking (restored reasoning)<br/>own sessions only" .-> GW
        H -- "I4 main calls: /v1 ?sh_session=RUNTIME<br/>auxiliary calls (vision, compression, titles…):<br/>/s/RUNTIME/v1 · Bearer runtime key" --> GW
        H -- "MCP stdio: read_document" --> MCP["MCP secure_docs<br/>local file reader<br/>var/uploads, var/workspace<br/>(SH_DOC_ROOTS to widen)"]
        MCP --> DOCS
        H -- "write_file · patch · read_file<br/>(paths confined by the gateway)" --> WS[("var/workspace<br/>files Hermes writes:<br/>Markdown · CSV · HTML · JSON<br/>purged after 30 days")]
        WS -. "Library" .-> P
        OP([Operator]) -. "admin key:<br/>kill-switch reset" .-> GW
        subgraph GW["Secure Hermes gateway: one FastAPI process (ADR-8)"]
            SES["sessions.py<br/>session = key owner + runtime + chat"]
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
            SES --> SM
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
    DOCS -- "images, scans, frames" --> L1
    SM -- "local-only lane" --> L2
    EG -- "I7 HTTPS api-key<br/>masked payload + contract" --> P1
    EG -. "fallback" .-> P2
```

What crosses each boundary:

| From → to | Carries | Protection |
|---|---|---|
| Browser → portal | The user's messages and uploads; the chat id | Loopback HTTP; the browser never sees a key |
| Portal → Hermes, Hermes → gateway | Plaintext conversation, inside the boundary; the chat id as a system-prompt marker | Loopback; bearer keys held by the portal backend and by Hermes's environment; sessions scoped by key (ADR-26) |
| Hermes auxiliary calls → gateway | Vision, compression, titles and eight more tasks, with the session in the URL path | Same runtime key; pinned in `deploy/hermes/config.yaml` (ADR-24) |
| Gateway → Core42 | Plaintext of this turn's new content (classification), images (transcription), or the whole conversation (local-only answer) | TLS, `api-key`. **Third-party processing: see ADR-6** |
| Gateway → Foundry | Masked messages with typed tokens and rank tags, the surrogate contract, policy-filtered tool definitions. No `name`, `user` or vendor fields | TLS, `api-key`; built from scratch from the masked segments after the guard |
| Gateway → portal (receipts) | Content-free records plus the masked text that already left | Runtime key; the caller's own sessions only |
| Gateway → portal (thinking) | The model's reasoning summary with real values restored (ADR-21) | Runtime key, own sessions only; in memory, never audited, expires with the vault |
| Hermes → `var/workspace` | Files Hermes writes, with real values | Paths confined by the gateway (`workspace_tools`); purged after 30 days unchanged |
| Gateway → disk | Content-free rows only: levels, decisions, counts, durations, payload SHA-256, token counts, cost | `test_audit_schema_has_no_content_columns` |
| Operator → gateway | Kill-switch reset | Operator key that no runtime holds (ADR-26) |

## One turn through the state machine

```mermaid
stateDiagram-v2
    [*] --> RECEIVED: auth (runtime key), session = owner + runtime + chat, JSON checks
    RECEIVED --> BLOCKED: tool limit reached, bad messages, workspace path outside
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
| `secure_hermes/portal/` | Web app (`static/`: HTML, CSS, JS) and backend-for-frontend: chat, attachments, thinking and tool steps, trace, Library (ADR-16, ADR-21) | 1,010 |
| `secure_hermes/attachments/` | Document service: type detection, extractors, labels, local vision, LibreOffice/ffmpeg/Whisper, MCP reader (ADR-17) | 1,860 |
| `secure_hermes/sanitizer/` | Segmentation, rules (checksums, money cells, Arabic names), dictionaries, NER, plausibility filter, pipeline | 1,290 |
| `secure_hermes/gateway.py` | State machine, guard loop, kill switch, tool authorisation, lanes, receipts, thinking | 810 |
| `secure_hermes/app.py` | HTTP endpoints in route groups, SSE rendering, composition root, retention loop | 470 |
| `secure_hermes/sessions.py` | Key-scoped, per-chat session ids (ADR-26) | 80 |
| `secure_hermes/local_model.py` | Core42 client: assess (level, spans, log-prob distribution) and answer | 290 |
| `secure_hermes/egress.py` | Foundry client: two transports, retries, fallback | 360 |
| `secure_hermes/guard.py` | Egress guard, two stages | 140 |
| `secure_hermes/vault.py` | Session vault, echo memory and store | 240 |
| `secure_hermes/masking.py`, `restore.py` | Tokens, rank tags, restoration, `<calc:>` | 470 |
| `secure_hermes/policy.py`, `audit.py`, `config.py`, `retention.py`, `textnorm.py`, `levels.py` | Policy, persistence, configuration, retention, normalisation | 720 |

Total: about 7,100 lines of Python in the package (plus the portal's page), 3,400 lines of tests
and 3,500 lines of evaluation, stress, end-to-end, load and operations scripts, all formatted
with `ruff format`. The HTTP layer is split into route groups (`app.py`: health, sessions,
documents, operator, chat) and the sanitizer into one method per step of §D (detect, floors,
classify, decide, mask).
