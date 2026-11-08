# Implemented architecture (as built, 2026-11-08)

This is the system that exists in this repository, not the target architecture. Differences
from the architecture document are recorded in [DECISIONS.md](DECISIONS.md).

Rendered versions of the three diagrams below (for the report and slides) are in
[`diagrams/`](diagrams/): `components.png`, `state-machine.png` and `sequence.png`, plus SVG files.
Re-render them with `make diagrams` after editing the `.mmd` sources.

![Components and trust boundary](diagrams/components.png)

## Components and trust boundary

```mermaid
flowchart LR
    subgraph ORG["Trust boundary: organisation laptop / host"]
        U([User, browser]) -- "I1 HTTP + SSE" --> P["sh-portal :8080<br/>AIN Assistant UI/UX<br/>chat · files · thinking · trace · Library<br/>holds Hermes and gateway keys"]
        P -- "I3 OpenAI Chat Completions" --> H["Hermes Agent v0.14 API server :8642<br/>(or Hermes CLI / web UI)<br/>isolated HERMES_HOME<br/>only provider = gateway"]
        P -- "I2 upload: POST /v1/documents" --> DOCS
        P -. "receipts: content-free records<br/>+ masked text that left;<br/>thinking: restored reasoning" .-> GW
        H -- "I4 OpenAI Chat Completions + SSE<br/>Bearer key, ?sh_session=" --> GW
        H -- "MCP stdio: read_document" --> MCP["MCP secure_docs<br/>local file reader<br/>allowed folders only"]
        MCP --> DOCS
        LIB[("var/library<br/>Word · PDF · Excel · CSV<br/>generated locally")]
        P --> LIB
        subgraph GW["Secure Hermes gateway: one FastAPI process (ADR-8)"]
            SM["gateway.py<br/>request state machine<br/>image/file parts → text"]
            DOCS["attachments/ (sh-docs)<br/>PDF · Office · e-mail · DB · archives<br/>labels · LibreOffice · Whisper (local)"]
            SAN["sanitizer/<br/>rules · dictionaries · Arabic head nouns<br/>GLiNER (CPU) · label read"]
            POL["policy.py<br/>config/policy.json (hot reload)"]
            V[("vault.py<br/>per-session AES-256-GCM<br/>in memory, 24 h TTL")]
            G["guard.py<br/>vault match + rescan"]
            EG["egress.py<br/>retries · route fallback"]
            R["restore.py<br/>tokens · calc · streaming"]
            A[("audit.py: SQLite<br/>content-free, hash chain")]
            SM --> DOCS
            SM --> SAN --> POL
            SAN <--> V
            SM --> G --> EG
            EG --> R
            R <--> V
            SM -.-> A
        end
    end
    subgraph C42["Core42, UAE (ADR-6: local-lane stand-in)<br/>receives plaintext"]
        L1["gpt-4o<br/>level + residual spans<br/>image transcription (vision)"]
        L2["gpt-5.1<br/>local-only / sovereign answers"]
    end
    subgraph AZ["Azure AI Foundry (ADR-7: cloud lane)<br/>receives masked text only"]
        P1["gpt-6.1-sol<br/>Responses API"]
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
| Hermes → gateway | Full conversation in plaintext (history, tool results, tool definitions) | Loopback, bearer key per runtime |
| Gateway → Core42 | Plaintext of this turn's new content (classification) or of the whole conversation (local-only answer) | TLS, `api-key`. **Third-party processing: see ADR-6** |
| Gateway → Foundry | Masked messages with typed tokens and rank tags, the surrogate contract, policy-filtered tool definitions. No `name`, `user` or vendor fields. | TLS, `api-key`; built from scratch from the masked segments |
| Portal → Hermes, Hermes → gateway | Plaintext conversation (inside the boundary) | Loopback, bearer keys held by the portal backend, never sent to the browser |
| Gateway → portal (receipts) | Content-free records plus the masked text that already left | Gateway key; masked copies kept in memory, expire with the vault |
| Gateway → portal (thinking) | The model's reasoning summary with real values restored (ADR-21) | Gateway key; in memory only, never audited, expires with the vault; Hermes's later echo of it is dropped before egress |
| Gateway → disk | Content-free rows only: levels, decisions, counts, durations, payload SHA-256, token counts, cost | `test_audit_schema_has_no_content_columns` |

## One turn through the state machine

```mermaid
stateDiagram-v2
    [*] --> RECEIVED: auth, session, schema checks
    RECEIVED --> ATTACHMENTS_READ: image/file parts read locally into text
    ATTACHMENTS_READ --> SANITIZED
    RECEIVED --> BLOCKED: tool limit, bad input
    RECEIVED --> SANITIZED: detect → label/rule floors → classify (Core42) → decide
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
| `secure_hermes/portal/` | AIN-style web app (chat, attachments, thinking and tool steps, trace, Library) + backend-for-frontend (ADR-16, ADR-21) | 1,000 |
| `secure_hermes/attachments/` | Document service: type detection, extractors, labels, local vision, LibreOffice/ffmpeg/Whisper, MCP server (ADR-17) | 1,500 |
| `secure_hermes/app.py` | HTTP endpoints, SSE rendering, composition root, retention loop | 240 |
| `secure_hermes/gateway.py` | State machine, guard loop, kill switch, tool authorisation, lanes | 355 |
| `secure_hermes/sanitizer/` | Segmentation, rules, dictionaries, NER, pipeline | 700 |
| `secure_hermes/local_model.py` | Core42 client: assess + answer | 198 |
| `secure_hermes/egress.py` | Foundry client: two transports, retries, fallback | 274 |
| `secure_hermes/guard.py` | Egress guard, two stages | 109 |
| `secure_hermes/vault.py` | Session vault and store | 149 |
| `secure_hermes/masking.py`, `restore.py` | Tokens, rank tags, restoration, calc | 366 |
| `secure_hermes/policy.py`, `audit.py`, `config.py` | Policy, persistence, configuration | 409 |

Total: about 2,500 lines of application code, 1,000 lines of tests, 300 lines of evaluation and smoke scripts.
