# Demo script: Final Implementation and Deployment (about 10 minutes)

A shot list for the recorded demonstration the brief asks for (§6, item 7). It covers the five
things the brief names: the main workflows end to end on the deployed system, the architecture
and key decisions, the test and evaluation results, how the system handles failures, and what
changed since the Initial Implementation. Every value on screen is synthetic.

The video of the Initial Implementation (12 November 2026, the classic single-user page) was
recorded automatically with a synthesized voice; `demo/` holds the scripts that made it and
[`demo/README.md`](../demo/README.md) says how. This script is for a presenter recording the final
build live.

## Before recording

```bash
make up            # device model :8089, gateway :8787, Hermes :8642, portal :8080, Open WebUI :8090 (about a minute)
```

```bash
make obs-up        # collector, Prometheus + alerts, Alertmanager, Grafana, Tempo, Loki (Docker)
```

```bash
make demo-files    # synthetic files in var/demo: labelled Word memo, bids.csv, scan, photo, Arabic memo, tool.exe
```

- Sign in to Open WebUI at http://127.0.0.1:8090 as the admin of `.env`, and in a private window as
  a second user (create one under **Admin Panel → Users**).
- Open Grafana at http://127.0.0.1:3000, or the port `make obs-up` printed if 3000 was taken (dashboard **Secure Hermes · SLOs and §K alerts**; user `admin`, password in `var/grafana_admin_password`).
- Keep a terminal in the repository, and open `docs/diagrams/architecture.png`,
  `docs/EVALUATION.md` §0, `docs/TRACEABILITY.md` and `docs/SUBMISSION.md`.

## Shot list

| Time | Show | Do and say |
|---|---|---|
| 0:00 | `docs/diagrams/architecture.png` | **Problem and idea.** Staff want a frontier model on confidential work and the content must not leave: mask locally, reason globally, restore by code. Walk the request path left to right (Open WebUI → portal → Hermes → gateway → model) and the eight gateway stages. Point at the three colours: plaintext stays on the host, masked text goes to the cloud lane, and the two red arrows are the honest part: Core42 and Foundry in the UAE stand in for the on-prem local model and do receive plaintext, Core42 to classify each turn and Foundry `gpt-5.6-sol` to answer Secret turns (ADR-6, ADR-40). The green box is the model on this machine: Sovereign turns and every turn that fails closed (ADR-41). |
| 1:00 | Same figure, lower half | **Deployment.** One host, five processes from `make up`; state on disk; the observability stack and the gateway container with its egress proxy in Docker Compose; the CI gate on every push. |
| 1:30 | Open WebUI, model **Secure Hermes · Agent**; attach `var/demo/award-memo.docx` and `var/demo/bids.csv`; ask *"Compare the bids and make a one-page decision brief as brief.docx and a workbook bids.xlsx with a total."* | **Main workflow 1: files in, files out.** The status line under the answer: level (from the file's Purview label), values masked, cloud lane, cost, time. Open the privacy receipt and **What the cloud model saw**: `[ORG_2]`, `[AMOUNT_1] (lower amount)`, the IBAN as a token. Download `brief.docx` and `bids.xlsx`: they hold the real names and amounts, and the `SUM` is computed; the cloud model only ever wrote tokens (ADR-20, ADR-35). |
| 3:00 | Ask in Arabic (the Arabic award memo from `var/demo`) | **Workflow 2: Arabic.** Right to left, Arabic names and Arabic-Indic digits masked and restored the same way. |
| 3:30 | Ask the Secret example (a defence briefing) | **Workflow 3: Secret does not go to the cloud lane.** Status line: Secret, local lane, nothing masked. Read the model on the receipt, `local:foundry:gpt-5.6-sol` (if the provider's content filter refuses the prompt, the receipt shows `local:device:` instead: the device answered, which is the designed fallback; rehearse the prompt once before recording): in this build the stand-in for the on-prem model answered from the unmasked request, in UAE North (ADR-40). Say that `SH_LOCAL_LANE=device` moves this onto the machine and what it costs in latency (EVALUATION §7d). |
| 4:00 | Click the **Sovereign** shield, ask about a personal record | **Workflow 4: Sovereign.** "On this device only": Qwen3.5-9B on llama.cpp answered; the level came from rules, dictionaries and GLiNER on this machine, and no provider was called, not even to classify (ADR-33). Show the receipt's model, which starts `local:device:`. |
| 4:30 | **Approve answer** under an answer; then the second user's window | **Review and isolation.** Answers are drafts until approved; the verdict is audited as hashes only. The second user sees none of the first user's chats or files; a direct link to the first user's file returns 404 (ADR-32). |
| 5:00 | Open WebUI and a terminal, one failure after another | **Failures, live.** (a) Upload `var/demo/tool.exe`: refused before anything is read. (b) `scripts/device_model.sh stop`, then a Sovereign question: an explicit 503, "the on-device model is unavailable … nothing left this machine", and no fallback to a provider (fail closed). `curl -s 127.0.0.1:8787/readyz` shows `"device_model": false`; `scripts/device_model.sh` brings it back. (c) `make demo-failures`: five malformed requests each get a typed 400 (`{"messages": 5}` returned 500 before the final review), then one user sending 125 calls in a minute gets `429 SH_RATE_LIMITED` with `Retry-After` for the calls over 120 while a second user is served (admission control, ADR-34). |
| 6:15 | Terminal: the last result in `results/adversarial/` (`make adversarial` takes about four minutes; if a run trips the kill switch, as one did on 11 December, `make kill-switch-reset` afterwards) | **Failures, systematically.** The attack battery on the running gateway: evasive layouts, prompt injection at the classifier, another key naming the session, malformed bodies and hostile files, 40 sessions at once, and Core42 or Foundry unreachable. Open the outage cases: with a provider down the turn is answered on this machine, and without the on-device model it is refused, never sent on unmasked (ADR-41). Say what the first run found in November and what the final review found in December (ADR-31, ADR-41). |
| 6:45 | Grafana dashboard, then one trace in Tempo | **Operations.** Request rate, error ratio, latency percentiles, lanes, guard hits; 18 alert rules: twelve for the reliability rows of the architecture document, plus six operational ones. Open one turn's trace: stage spans with levels and counts, never text (ADR-38). |
| 7:15 | Terminal: `make backup && make restore-drill`; then `.venv/bin/python scripts/release.py list` and `make verify-release RELEASE=<id>` (three releases are on this host, the deployed one starred; `results/release-2026-12-11.log` has the rollback drill: back to the first release in 52 s) | **Recovery and rollback.** An encrypted backup restored into a temporary folder with the audit chain verified; a signed release manifest checked; `make deploy RELEASE=<id> APPLY=1` is the rollback (about a minute: it restarts the stack, so show the log of the drill instead of running it mid-recording, and say what the drill found: a second release could not be deployed until the fix of 11 December). Mention crash recovery: a turn the process died in is closed as `CRASHED` at the next start. |
| 7:45 | Terminal: `make check`; then the green CI run on GitHub | **Tests.** Lint, mypy on every module and the offline suite of 892 tests (unit, integration with fake providers, property and contract tests), and the same gate plus a coverage floor, Semgrep, gitleaks, a CVE scan and an SBOM on every push. Name three failure tests and open one: classifier down (`test_classifier_failure_fails_closed`), a fail-closed turn kept off the cloud provider (`tests/test_device_model.py`), a foreign key naming a session (`tests/test_sessions.py`). |
| 8:15 | `docs/EVALUATION.md` §0 | **Results against the proposal's targets.** Read the met / not met column: leaked values, span recall and precision, utility against the unmasked baseline, level recall, latency p95, the 30-minute load test, cost. Then the targets that are **not** met and why: the held-out leak count on the frozen set, Arabic span recall and the false-positive share on that set, image pixel redaction, the canary, and NFR5 and NFR8 that need a pilot; and the on-device classifier's latency, which is why it is not the default lane. |
| 9:00 | `docs/TRACEABILITY.md` §0 and §0b | **What changed.** Multi-user front end, the on-device model, office files made by the agent, the sandboxed parser, signed policy, tracing and alerts, the egress proxy and container, releases and backups, the frozen 1,000-request set, the CI gate; and the response to the feedback. |
| 9:40 | `docs/TRACEABILITY.md` summary | **What is not built**, said plainly: SSO, the secrets manager, the GPU host, image pixel redaction, blind human reviewers; stand-in models. Close. |

## If something goes wrong during recording

| Symptom | What to do |
|---|---|
| Open WebUI says the model is unavailable | `make down && make up`; logs in `var/gateway.log`, `var/hermes-api.log`, `var/portal.log`, `var/webui.log` |
| Every answer is local, Open ones too | Check `config/policy.json` (`egress_enabled`) |
| Confidential answers are local, Open ones still go to the cloud model | The kill switch tripped (two severe guard hits in an hour); it reroutes only masked turns and a restart does not clear it. Reset it: `make kill-switch-reset` |
| A turn says no local model may answer it (503) | `/readyz` shows which part is down; `scripts/device_model.sh status`. The message says what was and was not sent (fail closed) |
| Grafana is empty | Send a few turns first; `make obs-verify` checks the whole chain |

## After recording

```bash
make down && make obs-down
```

Put the recording in `submission/Secure-Hermes-Final/07_Demo/` and run `make submission`.
