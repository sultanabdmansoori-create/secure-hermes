"""Build docs/final-report/Secure_Hermes_Final_Report.docx (run with the project's Python).

    python build_report.py <repo> <out.docx> [pages.json]

The appendix tables are read from the repository's own documents, so they cannot drift from them.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.shared import Cm

sys.path.insert(0, str(Path(__file__).parent))
from lib import GREY, INK, NAVY, SANS, TEAL, Report, auto_widths, cell_margins, font, grid, inline, md_table, spacing

REPO = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2])
PAGES = json.loads(Path(sys.argv[3]).read_text()) if len(sys.argv) > 3 and Path(sys.argv[3]).exists() else {}
DOCS = REPO / "docs"
FIG = DOCS / "final-report" / "material" / "figures"

R = Report()
doc = R.doc

SECTIONS = [
    "1. Executive summary",
    "2. Proposal alignment and response to feedback",
    "3. System architecture",
    "4. Implementation details",
    "5. Testing and evaluation",
    "6. Deployment and operations",
    "7. AI-assisted development",
    "8. Limitations and future work",
    "9. Individual contributions",
]
APPENDICES = [
    "Appendix A. Every target of the proposal, with its result",
    "Appendix B. Response to the Initial Implementation, point by point",
    "Appendix C. What changed, what is missing, what is a stand-in",
    "Appendix D. Test inventory and end-to-end results",
    "Appendix E. Operations reference",
    "Appendix F. The running system in pictures",
    "Appendix G. Index of engineering decisions",
    "Appendix H. Where each item of the submission is",
]

# =================================================================================================
# Cover
# =================================================================================================
R.blank_furniture(doc.sections[0])
p = doc.add_paragraph()
spacing(p, before=22, after=0)
font(
    p.add_run("MBZUAI  ·  AI IN PRODUCTION  ·  FINAL IMPLEMENTATION AND DEPLOYMENT DELIVERABLE"),
    SANS,
    8.2,
    TEAL,
    bold=True,
)
p = doc.add_paragraph()
spacing(p, before=16, after=0, line=0.95)
font(p.add_run("Secure Hermes"), SANS, 40, NAVY, bold=True)
p = doc.add_paragraph()
spacing(p, before=2, after=0)
font(p.add_run("Mask locally, reason globally"), SANS, 19, TEAL)
p = doc.add_paragraph()
spacing(p, before=14, after=0)
font(p.add_run("Final Implementation and Deployment Report"), SANS, 13.5, INK, bold=True)
p = doc.add_paragraph()
spacing(p, before=3, after=14)
font(p.add_run("Sultan Almansoori  ·  12 December 2026"), SANS, 10.5, GREY)

t = doc.add_table(rows=0, cols=2)
t.alignment = WD_TABLE_ALIGNMENT.CENTER
t.autofit = False
for k, v in [
    ("Repository", "https://github.com/sultanabdmansoori-create/secure-hermes (branch `main`)"),
    (
        "Submitted code",
        "commit `20af746`, deployed as signed release `c6eeda237cb6`; final build measured on 11 December 2026",
    ),
    (
        "Deployment host",
        "one MacBook Pro (Apple M4 Max, 36 GB); two managed model endpoints in the UAE; CI on GitHub Actions",
    ),
    (
        "Earlier deliverables",
        "Proposal and architecture, 25 October 2026; Initial Implementation, 12 November 2026 (commit `a55ebe1`)",
    ),
    (
        "Data and models",
        "Every dataset is synthetic. The evaluations call the real models; only the offline test suite uses scripted fakes",
    ),
]:
    r = t.add_row()
    a, b = r.cells
    a.width, b.width = Cm(3.6), Cm(R.width - 3.6)
    for c in (a, b):
        cell_margins(c, 42, 42, 0, 60)
    spacing(a.paragraphs[0], line=1.05)
    font(a.paragraphs[0].add_run(k.upper()), SANS, 7.4, GREY, bold=True)
    spacing(b.paragraphs[0], line=1.08)
    inline(b.paragraphs[0], v, 9.3, INK, base=SANS)
grid(t, [3.6, R.width - 3.6])
R.gap(12)

p = doc.add_paragraph()
spacing(p, after=4)
font(p.add_run("THE FINAL BUILD IN SIX NUMBERS"), SANS, 8.2, TEAL, bold=True)
font(p.add_run("    measured on 11 December 2026; section 5 says on which data"), SANS, 8.2, GREY)
R.tiles(
    [
        (
            "752 / 752",
            "Confidential-or-above requests recognised and kept masked or local. Target: recall ≥ 99%",
            "Met",
        ),
        (
            "97.2%",
            "of answers correct through the gateway, against 95.7% with no masking. Target: ≥ 90% of the baseline",
            "Met",
        ),
        ("4.2 s", "95th-percentile latency end to end. Target: ≤ 20 s", "Met"),
        ("1,817 / 1,817", "requests answered in 30 minutes at 20 sessions, with no error. Target: < 1% errors", "Met"),
        ("31 of 3,613", "sensitive values left the machine unmasked. Target: none in 1,000 requests", "Not met"),
        ("938 + 73", "offline tests passing in CI, and 73 of 73 attacks on the running gateway handled", "Met"),
    ]
)

p = doc.add_paragraph()
spacing(p, before=4, after=3)
font(p.add_run("CONTENTS"), SANS, 8.2, TEAL, bold=True)
t = doc.add_table(rows=1, cols=2)
t.alignment = WD_TABLE_ALIGNMENT.CENTER
t.autofit = False
half = R.width / 2
for cell, titles in zip(t.rows[0].cells, (SECTIONS, APPENDICES), strict=True):
    cell.width = Cm(half)
    cell_margins(cell, 0, 0, 0, 160)
    first = True
    for title in titles:
        p = cell.paragraphs[0] if first else cell.add_paragraph()
        first = False
        spacing(p, after=1.6)
        p.paragraph_format.tab_stops.add_tab_stop(Cm(half - 0.45), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
        is_app = title.startswith("Appendix")
        label = title.replace("Appendix ", "") if is_app else title
        font(p.add_run(label), SANS, 8.6, GREY if is_app else INK, bold=not is_app)
        font(p.add_run("\t" + str(PAGES.get(title, ""))), SANS, 8.6, GREY)
grid(t, [half, half])
p = doc.add_paragraph()
spacing(p, before=8)
inline(
    p,
    "Sections 1 to 9 are the main body, in eight pages. The appendices hold the complete tables behind each "
    "section and pictures of the running system; they are read from the repository's documents, which name the "
    "result file for every number.",
    8.6,
    GREY,
    base=SANS,
)

# =================================================================================================
# Main body
# =================================================================================================
body = R.new_section(restart_at=1)
R.furniture(body, "Secure Hermes: Mask locally, reason globally", "Final Implementation and Deployment Report")

# ---- 1 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[0])
R.lead(
    "Objective.",
    "Government staff want the reasoning quality of frontier cloud models for work on Confidential and Sensitive "
    "documents, and may not send that content outside the organisation. My proposal (*Mask Locally, Reason "
    "Globally*, 25 October 2026) set out the approach: a local step replaces each sensitive value with a typed "
    "token, a cloud model reasons over the masked text, and code restores the real values in the answer. Secret "
    "work never goes to the cloud model. Two properties gate a release: no sensitive value in what leaves the "
    "machine (privacy), and answers at least 90% as good as without masking (utility).",
)
R.lead(
    "The deployed solution.",
    "Secure Hermes is a privacy gateway that the Hermes Agent uses as its only model provider. Every model call "
    "the agent makes passes one state machine: attachments are read locally, sensitive values are detected, the "
    "level of the turn is decided, the values are masked, the payload is checked again, masked text goes to the "
    "cloud model, and the answer is restored. Several users work in Open WebUI with their own accounts; each "
    "answer carries a status line and a privacy receipt that shows the exact text the cloud model saw. The system "
    "runs as signed release `c6eeda237cb6` on one host: five processes started by `make up`, an observability "
    "stack with 18 alert rules, encrypted backups, and a container option whose network rule is verified. "
    "Appendix F shows it running.",
)
R.lead(
    "Main outcomes against the proposal's targets.",
    'Of the 18 target rows of the proposal, 10 are met (five of them with a stated limit, such as "on this '
    'host"), 2 are met on one measurement and missed on another, 1 is partial, 1 is not met, 2 are not built and '
    "2 cannot be measured without a pilot (Appendix A; Table 6 has the main rows).",
    after=2,
)
R.bullets(
    [
        "**Met.** Level recall 752 of 752 on the held-out set (lower bound 99.6%); restoration exact for 1,731 of "
        "1,731 tokens; utility 97.2% correct through the gateway against 95.7% unmasked; latency p95 4.2 s against a target of "
        "20 s; 20 concurrent sessions for 30 minutes with 0 errors in 1,817 requests; cost US$0.0006 a cloud "
        "request; every failed safeguard ends in a local answer or a refusal, never in an unmasked request to the cloud model.",
        "**Not met.** The main privacy target. On the held-out set 31 of 3,613 sensitive values left the machine "
        'unmasked: 25 Arabic names written after an attached "and", and 6 place names. Arabic span recall was '
        "98.3% against 99%, and 25.4% of masked values were not sensitive against a limit of 10%.",
        "**Not built or not measurable here.** Pixel redaction of images and canary releases are not built. "
        "Availability over weeks and task time against manual redaction need a pilot with users.",
    ]
)
R.note(
    "**Conclusion.** The system is deployable, observable and recoverable, and its utility, latency and load "
    "targets are met with margin. Its main privacy target is not met, so it is not ready for real Sensitive data "
    "until a new held-out test passes. All data in this project is synthetic."
)

# ---- 2 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[1])
R.lead(
    "Implemented requirements.",
    "The traceability matrix (`docs/TRACEABILITY.md`) traces all 97 requirements, decisions, components, "
    "interfaces and commitments of the proposal to code, tests and result files, each with one of five statuses. "
    "Since the Initial Implementation the counts moved as follows: Completed 29 to 34, Modified 25 to 31, Partial "
    "22 to 25, Simulated 4 to 2, Not implemented 17 to 5. Of the five functional requirements, three are "
    "Completed (FR1 level detection, FR3 exact restoration, FR4 fail closed) and two are Partial: FR2, because "
    "image pixels are not redacted and Arabic span recall is under its target, and FR5, because the agent is "
    "pinned to the gateway by configuration and a missing key, not by the network.",
)
R.lead(
    "Deviations and justifications.",
    "Thirty-one rows are built differently from the proposal, each by a recorded decision with its reason and its "
    "cost (`docs/DECISIONS.md`, ADR-6 to ADR-41). Table 1 lists the six that matter most.",
    after=3,
)
R.table(
    ["The proposal specified", "What is built", "Why", "What it costs"],
    [
        [
            "Twelve services on a GPU host, with PostgreSQL, Valkey and OPA",
            "One FastAPI process with one module a service and the same contracts; SQLite; a vault in memory (ADR-8, ADR-9)",
            "One host and one person: fewer parts that can fail",
            "No horizontal scaling; state lives in one process",
        ],
        [
            "Local model: Qwen3.5-9B on vLLM, on-premises",
            "Core42 `gpt-4o` classifies; Foundry `gpt-5.6-sol` answers Secret turns; Qwen3.5-9B on llama.cpp on the host answers Sovereign and fail-closed turns (ADR-6, 33, 40, 41)",
            "No GPU host. The device as the whole local lane was built and measured: too slow on a laptop (local stages p95 8.0 s against 6 s)",
            "By default two managed UAE endpoints receive plaintext, which is why only synthetic data is used",
        ],
        [
            "Cloud model: the Anthropic and OpenAI APIs",
            "Azure AI Foundry `gpt-6.1-sol`, with `gpt-5.6-sol` as fallback (ADR-7)",
            "The endpoints available to me",
            "One vendor on the cloud lane",
        ],
        [
            "Redaction of faces, stamps and signatures in images",
            "Images are read into text on the local lane; pixels never reach the cloud model (ADR-14, ADR-17)",
            "Pixel redaction models need a GPU host",
            "The cloud model reasons from a description",
        ],
        [
            "Keycloak, OpenBao, an OPA policy bundle",
            "Open WebUI accounts and roles; keys in a git-ignored `.env`; a JSON policy that can require two signatures (ADR-32, ADR-37)",
            "The same behaviour at the scale of this deployment",
            "No single sign-on and no key rotation service",
        ],
        [
            "Canary release at 10% of traffic",
            "Signed releases, verified and rolled back whole",
            "There is no production traffic to split",
            "A release is all or nothing",
        ],
    ],
    [22, 34, 26, 22],
    size=8.0,
    caption="The six largest deviations from the proposal.",
)
R.lead(
    "Response to feedback on the Initial Implementation.",
    "Table 2 answers the ten weaknesses that the Initial Implementation's report listed and five findings of "
    "independent reviews of the repository; Appendix B gives the evidence for every row. Three points are still "
    "open and six are addressed only in part; the last column says which.",
    after=3,
)
R.table(
    ["Point raised on the Initial Implementation", "What changed in the final build", "Now"],
    [
        [
            "1. The local lane was a third party: Core42 saw every turn",
            "A model on the machine answers Sovereign and fail-closed turns, and can be the whole local lane with one setting",
            "Addressed as an option; open as the default",
        ],
        [
            "2. No image redaction",
            "Images of Sovereign turns are read on the device; pixels still never reach the cloud model",
            "Open",
        ],
        [
            "3. Egress was pinned by configuration only",
            "An allowlisting proxy; the gateway container on a network with no other way out, run live (28 of 28 checks)",
            "Addressed for the gateway; open for the agent",
        ],
        [
            "4. Attachments were parsed in the process that holds the keys",
            "A sandboxed worker for each document, with no keys, no network and resource limits; an optional malware scan",
            "Addressed",
        ],
        [
            "5. Results came from small templated sets",
            "A frozen held-out set of 1,000 requests, an unmasked baseline, two LLM judges and a precision measurement",
            "Addressed; human reviewers open",
        ],
        ["6. One provider on the cloud lane", "Two routes on one resource; no second vendor", "Open"],
        [
            "7. One user on localhost",
            "Several users with accounts and roles; sessions, vaults, files and receipts per user; answers are drafts until approved",
            "Addressed; single sign-on open",
        ],
        [
            "8. No traces, alerts, signed releases or wider CI",
            "One content-free trace a turn, 18 alert rules, signed releases with rollback, encrypted backups, and a CI gate with types, security scans and a coverage floor",
            "Addressed; canary open",
        ],
        ["9. Arabic quality", "Rules fixed where each evaluation found a miss; no dedicated Arabic model", "Open"],
        [
            "10. A small adversarial corpus",
            "64 attacks became 73, all handled; property tests of masking and restoration",
            "Addressed in part",
        ],
        [
            "R1 to R5. Review findings: sessions not bound to keys, keys loaded too widely, four statuses overstated, no way to run without keys, unsafe failure paths",
            "Each reproduced, fixed and covered by a test that fails without the fix (ADR-26, 29, 30, 41); the statuses were corrected",
            "Addressed",
        ],
    ],
    [33, 49, 18],
    size=8.0,
    status=2,
    caption="Response to each point raised on the Initial Implementation.",
)

# ---- 3 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[2])
R.p(
    "Figure 1 is the system as it runs, checked against the ports, processes and routes of the deployed stack. "
    "The dashed box is the trust boundary: inside it, text is plain and travels on loopback only. Three arrows "
    "leave it, coloured by what they carry: green is masked text, red is plaintext to a managed UAE endpoint.",
    after=2,
)
R.figure(
    DOCS / "diagrams" / "architecture.png",
    R.width,
    "Final architecture of the deployed system (`docs/diagrams/architecture.png`).",
)
R.table(
    ["Component", "Responsibility", "Keys it holds"],
    [
        [
            "Open WebUI :8090",
            "Accounts, roles and chats for several users; the Secure Hermes pipe, the Sovereign switch and the review action",
            "none of a provider",
        ],
        [
            "Portal :8080",
            "Service API that maps each user and chat to a session; uploads; the classic single-user page",
            "agent and runtime keys",
        ],
        [
            "Hermes Agent :8642",
            "The agent loop and its file tools, confined to the user's folder; terminal, web and code execution are off; two MCP servers read and write documents",
            "none of a provider",
        ],
        [
            "Gateway :8787",
            "The request state machine: sessions, admission, documents, sanitizer, policy, masking and vault, egress guard, egress, restoration; audit, retention, metrics, tracing",
            "the provider keys, here only",
        ],
        [
            "On-device model :8089",
            "Qwen3.5-9B on llama.cpp: Sovereign turns, every turn that fails closed, and local answers the answer model does not give",
            "none",
        ],
        [
            "Core42 and Azure AI Foundry",
            "Core42 `gpt-4o`: level, residual spans, image text (plaintext). Foundry `gpt-6.1-sol`: reasoning over masked text; `gpt-5.6-sol`: masked fallback, and Secret answers (plaintext)",
            "managed",
        ],
        ["Observability (Docker)", "OpenTelemetry Collector, Prometheus, Alertmanager, Tempo, Loki, Grafana", "none"],
    ],
    [19, 62, 19],
    size=8.0,
    first_bold=True,
    caption="Component responsibilities.",
    keep=True,
)
R.lead(
    "Integration.",
    "The parts speak standard interfaces. Open WebUI calls the portal's service API with the user and chat, after "
    "the portal has proved that it holds the service key. The portal calls Hermes through OpenAI Chat Completions. Hermes's main "
    "model and all eleven auxiliary tasks are pinned to the gateway's OpenAI-compatible endpoint, so the gateway "
    "sees every model call; a session is the key's owner, the runtime and the chat together, so one user cannot "
    "name another user's session. The gateway builds the cloud payload from scratch from the masked segments and "
    "sends it to Foundry over the Responses API. Uploads enter through `POST /v1/documents` and are parsed in the "
    "sandboxed worker. Every state transition writes one state row and one hash-chained audit event in the same "
    "SQLite transaction. The gateway's database, logs, metrics and traces hold no request text; Open WebUI's chat "
    "history, uploads (for 24 hours) and the agent's workspace files do, on the local disk.",
)

# ---- 4 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[3])
R.lead(
    "Technologies.",
    "Python 3.12 with FastAPI and asyncio; SQLite; uv with lock files; Hermes Agent v0.14.0 pinned by "
    "commit; Open WebUI 0.13.5, unmodified, with three small functions of mine; GLiNER (`gliner_multi_pii-v1`) on "
    "CPU; llama.cpp; Whisper, LibreOffice and Tesseract for documents; OpenTelemetry, Prometheus, Grafana, Tempo "
    "and Loki; Docker Compose; GitHub Actions. The package is about 16,900 lines of Python in 59 modules, with "
    "11,400 lines of tests and 9,700 lines of evaluation and operations scripts.",
)
R.lead("Algorithms.", "One turn passes these steps in order, each a module of the gateway:", after=2)
R.bullets(
    [
        "**Detect.** A union of detectors: UAE rules with checksums (Luhn for Emirates IDs, mod-97 for IBANs), "
        "amounts in money columns, dictionaries, a rule for Arabic names and organisations, GLiNER at threshold "
        "0.4, and residual spans proposed by the local model.",
        "**Decide the level.** Labels in Office and PDF metadata and rule floors set a minimum. One "
        "schema-constrained classifier call returns the level, and its confidence is read from the token "
        "log-probabilities. Under 0.8 the level is raised, but only toward a higher level the classifier weighed; "
        "doubt about a lower level changes nothing (ADR-25). A session's level never falls.",
        "**Mask and seal.** Each value becomes a typed token such as `[PERSON_1]` or `[AMOUNT_2]`, with a rank "
        "tag so the model can compare amounts it cannot see. The same value gives the same token within a "
        "session. Values are sealed with AES-256-GCM, the session id as associated data, in memory for 24 hours.",
        "**Guard the exit.** Before anything leaves, the payload is matched against the vault and scanned again "
        "by a detector that has no vault access. One hit re-masks; a second keeps the turn local; two severe "
        "hits in an hour trip a kill switch that survives a restart.",
        "**Restore by code.** A streaming-safe parser holds back partial tokens, restores known ones, writes "
        "`[withheld]` for unknown or foreign ones, and evaluates `<calc:>` arithmetic locally, so totals are "
        "computed on the real numbers.",
    ]
)
R.lead(
    "Policy and routing.",
    "The level decides the lane and the tools (`config/policy.json`). On every turn that is not Sovereign, the "
    "classifier at Core42 reads the new content in plain text; that is the local-lane stand-in of Table 1.",
    after=3,
)
R.table(
    ["Turn", "Who answers", "What leaves the host"],
    [
        ["Open", "The cloud model", "The request as written; values in the agent's system prompt are still masked"],
        [
            "Confidential, Sensitive",
            "The cloud model, over masked text",
            "Typed tokens and rank tags only. At Sensitive a strict profile also masks quasi-identifiers",
        ],
        [
            "Secret",
            "The local answer model (`gpt-5.6-sol`, UAE North); the device if it filters or fails",
            "Plaintext to that managed endpoint, the stand-in for the on-premises model. Nothing to the cloud lane. Tools that write files are refused",
        ],
        [
            "Sovereign switch on",
            "The on-device model only",
            "Nothing from the turn: no provider is called, not even to classify. Not covered: the agent's auxiliary calls (titles, compression) and a file attached before the switch was on",
        ],
        [
            "A failed safeguard; Confidential and above while the kill switch is on",
            "The on-device model; a 503 if it is down",
            "Nothing to the cloud model. The classifier at Core42 may already have read the turn",
        ],
    ],
    [22, 36, 42],
    size=8.0,
    first_bold=True,
    caption="Where a turn goes, by level.",
    keep=True,
)
R.lead(
    "What the user sees.",
    "One status line under each answer gives the level, the number of values masked, the lane, the cost and the "
    "time. A privacy receipt shows why the level was chosen and the masked text that left. An answer is a draft "
    "until a person approves it, and the verdict is audited as hashes. Errors say what happened and what was not "
    "sent. Arabic is handled right to left. No user study has been done.",
)
R.lead(
    "APIs, models and databases.",
    "The gateway exposes OpenAI Chat Completions with server-sent events, `POST /v1/documents`, receipts, "
    "`/healthz`, `/readyz`, `/metrics` and two operator routes (kill-switch reset and audit export); "
    "`docs/API.md` documents every route, key and error code. Errors are typed (`SH_` codes), and a 429 carries "
    "`Retry-After`. Three model deployments are named in `config/models.json`: `gpt-4o` on Core42, and "
    "`gpt-6.1-sol` (reasoning effort medium) and `gpt-5.6-sol` on Azure AI Foundry in UAE North; the on-device "
    "model is Qwen3.5-9B, quantised to 4 bits. The audit database has six tables (`request`, `request_state`, "
    "`span_stat`, `egress_record`, `audit_event`, `answer_review`) and holds levels, decisions, counts, durations, payload hashes "
    "and cost, never content. Uploads have their own queue database, and Open WebUI keeps accounts and chats in "
    "its own. The vault is never on disk.",
)
R.lead("Key engineering decisions.", "Five decisions shaped the build; each records its reason and its cost.", after=2)
R.bullets(
    [
        "**A failed safeguard never becomes an unmasked request to the cloud provider (ADR-41).** A review of the 10 December build "
        "found that a turn kept local because a safeguard failed could reach the model that writes Secret "
        "answers, at the provider the safeguard protects from. Such turns are now answered on the device or "
        "refused with 503.",
        "**Provider keys live in one process (ADR-29).** Only the gateway reads them. The agent, the portal, "
        "Open WebUI and the document reader hold none, so none of them can call a provider directly.",
        "**Refuse rather than queue (ADR-34).** At most 32 requests in flight, where a request waits up to 10 s "
        "for a slot, and 120 model calls a minute a user; beyond that, 429. The cap sits where an admitted request still gets its p95.",
        "**The fast local lane is the default (ADR-40).** The on-device lane was built and measured first; on a "
        "laptop it missed the latency target, so it is an option and the default is stated plainly as a stand-in.",
        "**One process, same contracts (ADR-8).** Each service of the proposal is a module with the interface "
        "the proposal gave it, so a module can become a service later without changing its callers.",
    ]
)

# ---- 5 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[4])
R.lead(
    "Method.",
    "Testing has three layers. Offline tests replace the providers with scripted fakes, so every branch and "
    "every failure can be forced. Live batteries drive the real stack end to end: the front end, the agent, the "
    "gateway and the real models. Evaluations measure privacy and utility on synthetic English and Arabic data "
    "whose gold labels are the values the generator inserted: three templated sets of 96 requests, 288 "
    "attachments, and a frozen held-out set of 1,000 requests from 48 new templates in 8 domains, generated "
    "once and fixed by a manifest of hashes. A value counts as leaked if it appears whole in the payload that left "
    "(partial matches are reported apart), and each masked answer is paired with an unmasked baseline on the same "
    "item. The evaluations ran on 11 December on commit `4617cbb` with the matcher fix. The submitted code "
    "(`20af746`) adds five small fixes that do not touch detection, masking, routing or restoration; the offline "
    "tests, the smoke test, the attacks and the scenarios were repeated on it, and the frozen set, the load, "
    "stress and files runs were not.",
    after=3,
)
R.table(
    ["Kind", "What was run", "Result on the final build"],
    [
        [
            "Unit and integration",
            "938 offline tests in 32 files: agent loop 117, generated files 93, units 84, attachments 72, gateway 70, portal 66 and others",
            "All pass; 86% line coverage (CI fails under 82%)",
        ],
        [
            "Failure cases",
            "110 forced failures of every safeguard and provider, plus egress, device-model and sandbox failures",
            "All pass: a device answer, a typed 4xx or a 503, never an unmasked request to the cloud provider",
        ],
        [
            "Property and contract",
            "Hypothesis properties of masking and restoration; 12 tests against OpenAI's Chat Completions schema",
            "All pass",
        ],
        [
            "End to end, real stack",
            "Agent turns through portal and agent; files in 22 formats and out as Word, PDF, Excel, PowerPoint; multi-user scenarios",
            "Stress 12 / 12 and 36 / 36 at concurrency 4 (one later run 11 / 12); files 30 / 31, and 29 / 30 at concurrency 3; scenarios 37 / 37; 0 leaks in all. The repeated miss: the provider's filter refused a prompt-injection document",
        ],
        [
            "Adversarial",
            "73 attacks on the running gateway: evasive layouts 18, injection 6, isolation 4, malformed input 39, concurrency 2, provider outages 4",
            "73 / 73 on the measured build and on the submitted release; the day's first run read 71 / 73 through a wrong check",
        ],
        [
            "Operations drills",
            "Rollback across three releases; backup restored; a gateway killed mid-stream; the monitoring chain; the container network rule",
            "52 s; audit chain valid; 13 / 13; 14 / 14; 28 / 28",
        ],
        [
            "Static analysis and CI",
            "ruff, mypy on all modules, Semgrep, gitleaks, a CVE scan of both lock files, an SBOM, on every push",
            "Green on the submitted code (run 48768792849)",
        ],
    ],
    [17, 50, 33],
    size=8.0,
    first_bold=True,
    caption="Unit, integration, end-to-end and failure-case results.",
)
R.table(
    ["Target of the proposal", "Result on the final build", "Status"],
    [
        ["FR1. Level recall on Confidential or above ≥ 99%", "752 / 752 on the held-out set; lower bound 99.6%", "Met"],
        [
            "FR2. Span recall ≥ 99% in each language",
            "Held out: English 99.7%, Arabic 98.3%. Templated sets: 100%",
            "Met in English, not in Arabic",
        ],
        [
            "FR3, G4. Exact restoration; none across sessions",
            "1,731 / 1,731 tokens held out; 972 / 972 templated; foreign tokens withheld",
            "Met",
        ],
        ["FR4. Fail closed", "110 forced failures offline; live provider outages 4 / 4", "Met"],
        [
            "FR5. Every agent call through the gateway",
            "Main model and 11 auxiliary tasks pinned; the network rule covers the container only",
            "Partial",
        ],
        [
            "NFR1, G2. No disclosure in 1,000 held-out requests",
            "31 of 3,613 values left whole, in 31 of 846 cloud requests",
            "Not met",
        ],
        [
            "NFR2, G5. Utility ≥ 90% of the unmasked baseline",
            "97.2% against 95.7% (ratio 1.016); two LLM judges 0.98",
            "Met",
        ],
        ["NFR3, G6. p95 ≤ 20 s; first token ≤ 5 s; local stages ≤ 6 s", "4.2 s; 3.1 s; 1.3 s", "Met on this host"],
        [
            "NFR4. 20 sessions, 1 request/s for 30 min, < 1% errors",
            "1,817 / 1,817, 0 errors; p95 4.7 s under load",
            "Met",
        ],
        ["NFR6, G7. Cost < US$0.08 a request", "US$0.0006 a cloud request (the metered cloud lane)", "Met"],
        [
            "G1. Build gate",
            "Tests, types, security scans and SBOM on every push; releases signed, the image not",
            "Met, except image signatures",
        ],
        [
            "G3. False positives ≤ 10% of masked values",
            "2.8% on the templated set; 25.4% on the held-out set",
            "Not met on the held-out set",
        ],
        [
            "FR2 images; G8 canary; NFR5 availability; NFR8 task time",
            "Not built (pixel redaction, canary); need a pilot (NFR5, NFR8)",
            "Not implemented; not measurable here",
        ],
    ],
    [39, 42, 19],
    size=8.0,
    status=2,
    caption="Performance and model metrics against the proposal's targets (complete rows in Appendix A).",
)
R.lead(
    "What the held-out set showed.",
    "For a month the templated sets had reported no leak in 5,256 values. The frozen set found what eight "
    "templates hid. Its first pass (9 December) leaked 86 values, most of them identifiers that had no rule. Its "
    'second pass, on the final build, leaked 31: 25 Arabic names written after an attached "and", which the '
    "matcher could not place in the text, and 6 place names from one template. Each pass led to one general "
    "fix; with the second fix 9 values still leave on the affected requests. Those figures are post hoc, so I "
    "report them but do not count them as held-out results. The run also showed that the leak checker itself "
    "missed values after an Arabic particle; it was corrected, the final build's sets were measured again and the "
    "first frozen pass was recounted; runs of earlier builds were not. The recall of 752 of 752 has a price: 149 "
    "of 248 Open requests were raised and masked. And 9 of 145 Secret requests were rated Sensitive; end to end, "
    "10 left masked instead of staying local, none with a leak. Of the 1,000 requests, 846 went to the cloud "
    "model masked and 154 were answered on the local lane; the utility figure covers all of them.",
)
R.lead(
    "Performance.",
    "Under the 30-minute load the gateway used at most 836 MB of memory and 37.6% of one core on average; the on-device "
    "model holds 9.7 GB. No rate above one request a second was measured.",
)

# ---- 6 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[5])
R.lead(
    "Environment.",
    "One host, a MacBook Pro (Apple M4 Max, 36 GB, macOS), with every listener on 127.0.0.1, and two managed "
    "model endpoints in the UAE. CI runs the offline suite on Ubuntu.",
)
R.lead(
    "Configuration.",
    "Three files hold what an operator sets. `.env` is created by `make setup` with random local keys; the two "
    "provider keys are added by hand; it is git-ignored, and only the gateway reads the provider keys. `config/policy.json` maps levels to lanes and tools "
    "and sets the admission limits; it is reloaded on change, can require the signatures of two data owners, and "
    "a file that cannot be read switches egress off. `config/models.json` names the model deployments. "
    "The detection lists (`config/dictionaries/`, `quasi_identifiers.json`, `allowlist.json`) and the agent's "
    "and the front end's settings (`deploy/`) are versioned beside them. Versions are pinned: lock files (the "
    "container's with hashes), the base image by digest, Hermes and the CI actions by commit. A release manifest "
    "records the SHA-256 of each model file; their download is not pinned to a revision.",
)
R.lead(
    "Deployment steps.",
    "From a clean clone: `make setup`, `make models`, `make hermes-install`, `make webui-install`, `make up`, "
    "then `make check` and `make smoke`. `make clean-room` repeats the install in an empty folder (it passed on the measured build). A "
    "release is cut with `make release`, which signs a manifest of the commit, the locks, the configuration and "
    "the hashes of code and model files; `make deploy RELEASE=<id> APPLY=1` verifies it and restarts the stack "
    "from that tree. `make docker` runs the gateway in a hardened container whose only way out is the proxy.",
)
R.lead(
    "Monitoring and logging.",
    "`/healthz` says the process is up and `/readyz` reports each dependency by name. Logs are content-free text lines. `/metrics` gives "
    "requests by lane, level and decision, refusals, guard hits, latency and cost. Each turn is one "
    "OpenTelemetry trace whose attributes come from an allowlist. `make obs-up` starts Prometheus with 18 alert "
    "rules, Alertmanager, Grafana with an SLO dashboard, Tempo and Loki; `make obs-verify` checks the whole "
    "chain live, including that no request value is in any trace or log (14 of 14). The audit chain can be "
    "exported for a SIEM.",
)
R.lead(
    "Rollback and recovery.",
    "Three signed releases were deployed in turn and rolled back in 52 seconds; the drill found a real defect (a "
    "second release could not be deployed), which was fixed before the release of the submitted code. Backups "
    "are encrypted and daily; the restore drill rebuilt the database and verified its audit chain of 88,449 "
    "events. A turn interrupted by a crash is closed as `CRASHED` at the next start and the client's retry "
    "re-masks to the same bytes: a gateway killed in the middle of a streamed answer passed 13 of 13 checks. "
    "Table 7 lists what a turn does when a part fails; Appendix E has every case.",
    after=3,
)
R.table(
    ["Failure", "What the turn does"],
    [
        [
            "The classifier, the detector or the egress guard fails or runs over its budget",
            "It fails closed: the on-device model answers, or the turn is refused with 503 if that model is down. Nothing unmasked reaches the cloud provider",
        ],
        [
            "The cloud model is unreachable",
            "Before the first token: three attempts, the second route, then the device. After it: the stream ends with an error frame and nothing is retried",
        ],
        ["The on-device model is down on a Sovereign turn", "503; never a fallback to a provider"],
        ["Too many requests", "429 with `Retry-After`; other users are still served"],
        ["A malformed request or file", "A typed 400, 413, 415 or 422; never a 500"],
        [
            "The gateway is killed in the middle of a turn",
            "The request is closed as `CRASHED` at the next start, and the retry is linked to it",
        ],
        [
            "`policy.json` is saved with an error",
            "The rules in force stay, and egress is switched off until the file is valid again",
        ],
    ],
    [36, 64],
    size=8.0,
    first_bold=True,
    caption="Failure behaviour of the deployed configuration.",
    keep=True,
)
R.lead(
    "Capacity and scaling.",
    "The first limit a growing load meets is the admission cap, by design. Behind it, detection runs one "
    "inference at a time on CPU, the on-device model has three slots, and the audit store is SQLite on local "
    "disk. To scale: the detector behind an HTTP interface on a GPU; the audit store in PostgreSQL, which one "
    "module writes to; the vault in a shared encrypted store, then gateway replicas with session affinity; and "
    "vLLM in place of llama.cpp, which the client already accepts. None of this is built.",
)

# ---- 7 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[6])
R.lead(
    "Tools and purpose.",
    "Claude Code (Anthropic), with Claude Opus 5.5 and later Claude Fable 5.2, wrote most of the package, the "
    "tests, the evaluation and operations scripts and the project's documents, at my direction. Sub-agents built "
    "bounded features in separate git worktrees, each from a written brief with a file scope. Other sub-agents "
    "acted as independent reviewers that graded the repository without seeing my assessment. The demo was "
    "recorded by a Playwright script and narrated with an ElevenLabs voice. `docs/AI_USAGE.md` declares each tool.",
    after=2,
)
R.lead("How generated code was validated.", "", after=1)
R.bullets(
    [
        "**Tests that fail first.** A fix comes with a regression test unless the declaration says why not, and for the security fixes the test was run "
        "against the code with the fix removed to see it fail.",
        "**Measured, not assumed.** Provider behaviour was probed live before the design relied on it, and "
        "changes to detection, masking or routing were followed by an evaluation with the real models.",
        "**Independent checks.** Reviewer findings were reproduced before they were fixed; a clean-room install "
        "and the CI gate repeat the build from nothing.",
        "**A record of what was wrong.** The declaration lists 120 defects found in AI output and what was done "
        "about each (two remain open in whole or in part): for example a status line that showed a refused turn as sent to the cloud, and a leak checker "
        "that undercounted leaks.",
    ]
)
R.p(
    "The lesson I take from it: generated code that passes its own tests can still be wrong for the system. The "
    "defects that mattered were found by held-out data, attacks and drills, not by unit tests.",
)

# ---- 8 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[7])
R.lead("Known issues.", "", after=1)
R.bullets(
    [
        "**Privacy on new data.** 31 values leaked on the held-out set, and the fixes are measured post hoc "
        "only. Rules written one particle at a time will not cover Arabic morphology.",
        "**Level errors in the unsafe direction.** 9 of 145 Secret requests were rated Sensitive; end to end, 10 left masked.",
        "**Plaintext at two managed endpoints by default.** Core42 classifies every turn that is not Sovereign, "
        "and Foundry writes Secret answers. The on-device lane removes this but is too slow on a laptop.",
        "**Over-masking.** A quarter of masked values on the held-out set are not sensitive, most in Arabic.",
        "**Enforcement on the host.** The agent is kept on the gateway by configuration; the network rule "
        "covers the container option only.",
    ]
)
R.lead(
    "Missing functionality.",
    "Pixel redaction; single sign-on and a secrets service; canary releases; an alert receiver; an image built, "
    "signed and scanned in CI; a second cloud vendor; the two human reviewers and the user study of the proposal.",
)
R.lead(
    "Technical trade-offs.",
    "Recall was bought with over-masking. Latency was bought with a stand-in local lane. Simplicity was bought "
    "with one process, SQLite and a vault in memory, which limits the system to one host and one request a "
    "second as measured. Refusing at the admission cap trades availability under bursts for predictable latency.",
)
R.lead(
    "Future work, in order.",
    "(1) A new and larger held-out set reviewed by a native Arabic speaker, with Arabic clitics handled by "
    "morphological analysis. (2) A GPU host with the on-device model as the whole local lane, which removes "
    "both plaintext stand-ins. (3) Pixel redaction. (4) Network enforcement and one runtime container a user. "
    "(5) PostgreSQL and a shared vault, then replicas and a canary. (6) A pilot for availability and task time.",
)

# ---- 9 ------------------------------------------------------------------------------------------
R.h1(SECTIONS[8])
R.p(
    "This is a one-person project. I am the sole author of the proposal and the architecture, and the only "
    "committer to the repository.",
    after=3,
)
R.table(
    ["My responsibility", "Evidence"],
    [
        [
            "Problem framing, the proposal and the production architecture; the two validation experiments",
            "The architecture document of 25 October; `experiments/` (code, data and raw results)",
        ],
        [
            "Direction of the build and its decisions: Open WebUI for several users, attachments and files of every kind, the portal's design, the agent's own file tools, showing the model's thinking, the low-confidence rule",
            "`docs/DECISIONS.md`: the rows that record my request or decision (ADR-16, 20, 21, 25, 32, 35)",
        ],
        [
            "Acceptance testing in the browser, which found the agent-loop failure of 9 November and led to the stress and file tests",
            "`docs/EVALUATION.md` §5 and §6; `results/stress/`, `results/e2e-artifacts/`",
        ],
        [
            "Review of AI-written code, tests and documents; direction of the demo; the judgment of what the results mean, including what is not met",
            "`docs/AI_USAGE.md`; `docs/EVALUATION.md` §0 and §8",
        ],
    ],
    [56, 44],
    size=8.0,
    caption="Responsibilities and evidence.",
    keep=True,
)
R.p(
    "Most of the code was written by Claude Code at my direction, and all but three commits carry its co-author "
    "line; I do not present generated code as hand-written. What is mine is the problem, the architecture, the "
    "decisions, the acceptance of each part and the reading of the results. `docs/AI_USAGE.md` §3 lists, "
    "component by component, the files I explain and can change in the defence.",
)

# =================================================================================================
# Appendices
# =================================================================================================
app = R.new_section()
R.furniture(app, "Secure Hermes: Mask locally, reason globally", "Appendices")


def whole_sentences(text: str, limit: int) -> str:
    """The first sentences of a cell that fit in the limit; always at least one, never a cut one."""
    parts = re.split(r"(?<=[a-z0-9)`”\"][.])\s+(?=[A-Z`(])", text)
    out = parts[0]
    for part in parts[1:]:
        if len(out) + 1 + len(part) > limit:
            break
        out += " " + part
    return out.rstrip(".")


def source(text: str):
    """Add the grey line that says which document a table is read from."""
    R.p(text, after=4, size=8.8, color=GREY, align=False, keep=True)


def md(path: str, after: str, nth: int = 0, widths=None, size=7.6, status=None, cols=None, first_bold=False, cap=None):
    """Add a table read from one of the repository's Markdown documents."""
    head, rows = md_table(REPO / path, after, nth)
    if cols:
        head = [head[c] for c in cols]
        rows = [[r[c] if c < len(r) else "" for c in cols] for r in rows]
    rows = [r + [""] * (len(head) - len(r)) for r in rows]
    R.table(head, rows, widths or auto_widths(head, rows), size=size, status=status, first_bold=first_bold, caption=cap)


# ---- A ------------------------------------------------------------------------------------------
R.h1(APPENDICES[0])
source(
    "From `docs/EVALUATION.md` §0. One row a target of the proposal (requirements FR1 to FR5 and NFR1 to NFR8, "
    "gates G1 to G8). Section references (§) are to that document, which names the command and the result file "
    "for every number."
)
with (DOCS / "final-report" / "material" / "targets.csv").open(encoding="utf-8") as f:
    rows = list(csv.reader(f))
R.table(
    ["Target of the proposal", "Result on the final build", "Status", "Why, and where"],
    rows[1:],
    [17, 32, 14, 37],
    size=7.5,
    status=2,
)

# ---- B ------------------------------------------------------------------------------------------
R.h1(APPENDICES[1], new_page=True)
source(
    "From `docs/TRACEABILITY.md` §0b. Points 1 to 10 are the weaknesses the Initial Implementation's report "
    'listed; R1 to R5 are findings of the independent reviews. "Open" means the point still stands.'
)
md("docs/TRACEABILITY.md", "## 0b.", widths=[4.5, 26, 32.5, 20, 17], status=4, size=7.0)

# ---- C ------------------------------------------------------------------------------------------
R.gap(10)
R.h1(APPENDICES[2])
R.h2("C.1  What changed since the Initial Implementation")
source(
    "From `docs/TRACEABILITY.md` §0. The Initial Implementation was commit `a55ebe1` (40 commits); the final code is commit `20af746` (90 commits)."
)
md("docs/TRACEABILITY.md", "## 0. What changed", nth=1, widths=[13, 25, 40, 22], size=7.4, first_bold=True)
R.h2("C.2  Not implemented or not met, with impact")
source("From `docs/SUBMISSION.md`.")
md("docs/SUBMISSION.md", "## Not implemented or not met", widths=[25, 36, 39], size=7.5)
R.h2("C.3  Mocked, simulated and stand-in components")
source(
    "From `docs/SUBMISSION.md`. Nothing else is mocked: every reported number comes from the real gateway, the real agent and the real models, on synthetic data."
)
md("docs/SUBMISSION.md", "## Mocked, simulated", widths=[25, 43, 32], size=7.5)

# ---- D ------------------------------------------------------------------------------------------
R.gap(10)
R.h1(APPENDICES[3])
R.h2("D.1  Automated tests, file by file")
source(
    "From `docs/EVALUATION.md` §1. `make check` runs lint, types and these tests in under two minutes; `make test-live` runs the three live tests."
)
md("docs/EVALUATION.md", "## 1. Automated tests", widths=[23, 10, 13, 54], size=7.3, first_bold=True)
R.h2("D.2  Other results of the final build")
source("From `docs/EVALUATION.md` §0: measures with no target in the proposal.")
md("docs/EVALUATION.md", "Other results of the final build", widths=[22, 50, 28], size=7.4, first_bold=True)

# ---- E ------------------------------------------------------------------------------------------
R.gap(10)
R.h1(APPENDICES[4])
R.h2("E.1  What runs where")
source('From `docs/ARCHITECTURE.md`, "The deployed system".')
md("docs/ARCHITECTURE.md", "## The deployed system", widths=[20, 36, 24, 20], size=7.4)
R.h2("E.2  What a turn does when a part is down")
source(
    'From the README, "Failure behaviour". Every row is a test; the provider outages, the stopped on-device model and the killed gateway were also run live.'
)
md("README.md", "### Failure behaviour", widths=[30, 42, 28], size=7.4)
R.h2("E.3  Releases, rollback and backups")
md("README.md", "### Releases, rollback and backups", widths=[28, 72], size=7.6, first_bold=True)
R.h2("E.4  Capacity and scaling")
source("From `docs/ARCHITECTURE.md`: what limits each part, what was measured, and how it would be scaled.")
md("docs/ARCHITECTURE.md", "## Capacity and scaling", widths=[15, 27, 20, 38], size=7.3, first_bold=True)

R.h2("E.5  To check the system quickly")
R.table(
    ["With", "Commands", "What it shows"],
    [
        [
            "No provider keys",
            "`make setup`, `make check`, then `make models && make hermes-install && make up-offline`",
            "Lint, types and the 938 offline tests in under two minutes; the system on http://127.0.0.1:8080 with models labelled as simulated",
        ],
        [
            "The Core42 and Azure Foundry keys in `.env`",
            "`make up`, `make smoke`, `make demo-failures`, `make adversarial`",
            "The whole stack with real models; a streamed English and an Arabic turn; typed errors and the rate limit; the 73 attacks",
        ],
        [
            "Docker",
            "`make obs-up`, `make obs-verify`, `make docker`, `make isolation-check ARGS=--real`",
            "The monitoring chain live (14 checks) and the container network rule (28 checks)",
        ],
    ],
    [20, 42, 38],
    size=7.8,
    first_bold=True,
)

# ---- F ------------------------------------------------------------------------------------------
R.h1(APPENDICES[5], new_page=True)
source(
    'Frames of the recorded demo of 12 December 2026, without captions. The scenes marked "recorded on the '
    'running system" are the deployed release answering in the browser; the others are drawn from captured '
    "output and result files (`docs/DEMO_SCRIPT.md`)."
)
PICS = [
    (
        "03_workflow_files_status_line.jpg",
        "A Word memo and a CSV in, a brief and a workbook out. The status line reads: Sensitive, 20 values masked, masked to the cloud model.",
    ),
    (
        "04_masked_payload.jpg",
        'The privacy receipt\'s "masked payload": the exact text the cloud model received, with typed tokens in place of every value.',
    ),
    (
        "05_files_written_by_the_agent.jpg",
        "The two files the agent wrote, with real values restored on the machine; the workbook's totals are formulas.",
    ),
    (
        "06_secret_local_lane.jpg",
        "A Secret request stays off the cloud lane; the receipt names the model that answered.",
    ),
    (
        "07_readiness_probe.jpg",
        "The readiness probe names the dependency that is down; meanwhile Sovereign turns are refused, not rerouted.",
    ),
    (
        "08_invalid_input_and_overload.jpg",
        "Malformed requests get typed 400 errors; calls over the limit get 429 with Retry-After while a second user is served.",
    ),
    ("09_attack_battery.jpg", "The attack battery on the running gateway: 73 of 73 cases, by family."),
    (
        "10_recovery_and_rollback.jpg",
        "Backup and restore drill, signed releases with rollback, and the crash drill's 13 checks.",
    ),
    ("11_tests_and_ci.jpg", "The local gate (`make check`) and the same gate in GitHub Actions."),
    (
        "12_results_against_targets.jpg",
        "Results against the proposal's targets: met, not met, and not built or not measurable.",
    ),
]
for i, (name, caption) in enumerate(PICS):
    R.figure(FIG / name, 15.6, caption, label=f"Figure F.{i + 1}")

# ---- G ------------------------------------------------------------------------------------------
R.h1(APPENDICES[6], new_page=True)
source(
    "From `docs/DECISIONS.md`, which gives the full text, the reason and the evidence of each. ADR-1 to ADR-5 "
    "are the proposal's own decisions and are kept."
)
text = (DOCS / "DECISIONS.md").read_text(encoding="utf-8")
adr = [
    [
        "ADR-6",
        "Local lane runs on Core42, not on-premises vLLM",
        "A third party receives plaintext; the on-device lane was added later as an option (ADR-33, ADR-36, ADR-40)",
    ],
    [
        "ADR-7",
        "Cloud lane runs on Azure AI Foundry, not the Anthropic and OpenAI APIs",
        "One vendor on the cloud lane; `gpt-6.1-sol` needs the Responses API",
    ],
]
for line in text.split("\n"):
    m = re.match(r"^\| \*\*(ADR-\d+)\*\* ([^|]+)\|(.*)\|\s*$", line)
    if m:
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", m.group(3))]
        cost = cells[-1] if cells else ""
        cost = re.sub(r"\s+", " ", cost)
        cost = whole_sentences(cost, 240)
        adr.append([m.group(1), m.group(2).strip(), cost])
R.table(["ADR", "Decision", "Trade-off accepted"], adr, [8, 40, 52], size=7.4, first_bold=True)

# ---- H ------------------------------------------------------------------------------------------
R.gap(10)
R.h1(APPENDICES[7])
source(
    "From `docs/SUBMISSION.md`. The submission folder is numbered as the brief numbers the package; `make submission` builds it from the committed repository."
)
md("docs/SUBMISSION.md", "## The required package", widths=[4, 20, 42, 34], size=7.6)

doc.core_properties.title = "Secure Hermes: Final Implementation and Deployment Report"
doc.core_properties.author = "Sultan Almansoori"
doc.core_properties.subject = "MBZUAI, AI in Production: Final Implementation and Deployment Deliverable"
(OUT.parent / "titles.json").write_text(json.dumps(SECTIONS + APPENDICES))
doc.save(str(OUT))
print("wrote", OUT)
