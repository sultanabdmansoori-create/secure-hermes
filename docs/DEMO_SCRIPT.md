# The recorded demo: what it shows and how it was made

`Secure_Hermes_Final_Demo.mp4` (9.7 minutes, 1920 x 1080, 30 frames a second,
captions on screen and in the `.srt` beside it) is the recorded demonstration the brief asks for
(§6, item 7). It covers the five things the brief names:
the main workflows end to end on the deployed system, the architecture and key decisions, the
test and evaluation results, how the system handles failures, and what changed since the Initial
Implementation. Every value on screen is synthetic.

**How it was made, and what is disclosed.** The film was made on 12 December 2026. Its live
scenes (marked "recorded on the running system") were recorded automatically on the deployed
system: signed release `c6eeda237cb6` of commit `20af746`, started by `make deploy`, with the real
Core42 and Azure AI Foundry endpoints and the on-device model. A Playwright script drives Open
WebUI and Grafana in a browser; nothing is mocked. The film shows that recording in a window, zooms
on the part being described and puts notes beside it; where the recording waited for a model or a
page, it runs faster and a badge on screen gives the factor and the real time. The other scenes are
drawn by the film's own page from data read from the system and the repository (the captured
output of `make demo-failures`, `make check` and the drills, the attack battery's result file, the
workbook the agent wrote, the readiness probe's replies); the results scene shows the figures of
`docs/EVALUATION.md` §0. The narration is a **synthesized voice** (ElevenLabs) reading
`demo/scenes.json`, whose text is also the captions, and the quiet music under it was generated
with the same service. The scripts, the animated pages and the narration text were written with
Claude Code at the author's direction, as `docs/AI_USAGE.md` declares. `demo/README.md` says how
to reproduce it.

## Contents

| Time | Scene | What is on screen |
|---|---|---|
| 0:00 | **About this recording** | Title: the name, a sentence being masked into tokens, and how the recording was made (the release it was recorded on, shortened waits, synthesized voice, synthetic data) |
| 0:22 | **Architecture and key decisions** | Animated: the problem, the idea (mask, reason, restore), then the architecture drawn step by step: the request path, the gateway's eight stages with one sentence followed through them, and which model receives masked text and which receive plain text |
| 1:27 | **Deployment** | Animated: one host and its five processes, state on disk, the observability stack and the container option, the signed releases, the CI gate, and the commands from a clean clone |
| 1:50 | **Workflow 1: files in, files out** | Open WebUI, recorded live: a Word memo and a CSV attached, a decision brief (`brief.docx`) and a workbook (`bids.xlsx`) asked for; the answer with real values; the status line |
| 2:21 | **Workflow 1: what the cloud model saw** | Recorded live: the privacy receipt and the "masked payload" panel (the text the cloud model saw, tokens in place of values); then the two files the agent wrote: the brief's first page and the workbook's cells with their formulas |
| 2:54 | **Workflow 2: Arabic** | Recorded live: an Arabic memo and an Arabic question; right-to-left answer, Arabic names and Arabic-Indic digits masked and restored |
| 3:09 | **Workflow 3: Secret stays off the cloud lane** | Recorded live: a Secret request; status line "Secret · local lane only"; the receipt names the model that answered and says the cloud lane was not used |
| 3:41 | **Workflow 4: Sovereign, on this device only** | Recorded live: the Sovereign switch on; answered by the model on this machine |
| 4:01 | **Review and isolation between users** | Recorded live: an answer approved (the verdict is audited as hashes); then a second user: no chats of the first, and the first user's chat link does not open |
| 4:26 | **Failure 1: a hostile file** | Recorded live: an executable attached; it is refused by type before it is opened, the user is told, and the turn carries on without it |
| 4:37 | **Failure 2: a dependency is down (fail closed)** | Recorded live: the on-device model is stopped and a Sovereign question asked; an explicit refusal, nothing sent to a provider. Then the output of `/readyz` with the model down and after it is started again |
| 5:03 | **Failure 3: invalid input and overload** | `make demo-failures`, its real output: five malformed requests get typed 400s; calls over 120 in a minute get 429 with `Retry-After` while a second user is served |
| 5:22 | **Failures, systematically: the attack battery** | The attack battery's last result file: 73 cases by family (evasive layouts, injection, isolation, malformed input, concurrency, provider outages), one square a case |
| 5:55 | **Operations: metrics, alerts, traces** | Grafana, recorded live: the SLO dashboard (with its red availability panel explained), then the trace of the files turn of this recording in Tempo: one span a stage, no request text |
| 6:23 | **Recovery and rollback** | From the captured runs and result files: encrypted backup and restore drill with the audit chain verified, the signed releases, the rollback drill, and the crash drill's 13 checks |
| 7:01 | **Tests and the CI gate** | `make check`, its real output shown faster (lint, mypy, the offline suite), and the green GitHub Actions run of the code |
| 7:26 | **Results against the proposal's targets** | The targets of the proposal from `docs/EVALUATION.md` §0 in three columns: met, not met, and not built or not measurable without a pilot |
| 8:32 | **What changed since the Initial Implementation** | `docs/TRACEABILITY.md` §0 and §0b: then and now, the rows marked Not implemented (17 to 5), and the response table |
| 9:11 | **What is not built; close** | What is not built, and the summary |

Mapping to the brief: main workflows end to end, scenes at 1:50 to 4:01; architecture
and key decisions, 0:22 and 1:27; how failures are handled, 4:26 to
6:23; test and evaluation results, 7:01 and 7:26; what changed since the Initial
Implementation, 8:32.

## Narration

**0:00 About this recording.** Secure Hermes: mask locally, reason globally. This is the demonstration of the final implementation and deployment for the AI in Production course. The live scenes were recorded automatically on the running system, with the waiting for models shortened. The narration is a synthesized voice, and every name, number and document on screen is synthetic.

**0:22 Architecture and key decisions.** The problem. Staff want a frontier model for confidential government work, and the content must not leave the organisation. The idea is to mask locally, reason globally, and restore by code. A request goes from Open WebUI to the portal, to Hermes Agent, and to the gateway, which is the agent's only model provider. The gateway runs eight stages. It identifies the session, reads attachments in a sandboxed worker, finds sensitive values, applies the signed policy, replaces each value with a typed token, checks the payload with an egress guard, sends it, and restores the answer from an encrypted vault. The colours are the honest part. Green is masked text to the cloud model. The two red arrows are plain text leaving this machine: Core42 classifies each turn, and Azure AI Foundry in UAE North answers Secret turns. They stand in for the on-premises model of the proposal. The green box is the model on this machine. It answers Sovereign turns and every turn that fails closed.

**1:27 Deployment.** The deployment. One host runs five processes, started by make up. State stays on disk and is never committed. The observability stack runs in Docker Compose, and so does the container option, where the gateway's only way out is an allow-listing proxy. Releases are signed and can be rolled back, and a GitHub Actions gate runs on every push.

**1:50 Workflow 1: files in, files out.** The first workflow: files in, files out. I attach a Word memo that carries a Microsoft Purview label, and a CSV of bids, and ask the agent for a one-page decision brief as a Word file and a workbook with a total. Both files are read on this machine. The status line under the answer shows the level, how many values were masked, the lane, the cost and the time. The agent wrote two files, and the answer is a draft until a person approves it.

**2:21 Workflow 1: what the cloud model saw.** The privacy receipt lists what was masked: amounts, dates, organisations, people, a code name, an ID and an IBAN. This panel shows exactly what the cloud model received: typed tokens in place of each organisation and person, and amounts with a rank tag, so the model can compare the bids without seeing them. Here are the files as the user downloads them. The brief holds the real names and amounts, restored on this machine. In the workbook the total is a formula. The cloud model only ever wrote tokens.

**2:54 Workflow 2: Arabic.** The second workflow is Arabic. The memo is written right to left, with Arabic names, organisations and amounts. They are detected, masked and restored the same way, and the answer comes back in Arabic with the real names.

**3:09 Workflow 3: Secret stays off the cloud lane.** The third workflow: a request labelled Secret. Secret content never goes to the cloud lane. The receipt says so: Secret, local lane, nothing masked, and it names who answered. In this build the stand-in for the on-premises model answered from the unmasked request, in UAE North. That is a deviation from the proposal, and it is why this build uses synthetic data only. One setting moves this lane onto the device, at a cost in latency that the evaluation reports.

**3:41 Workflow 4: Sovereign, on this device only.** The fourth workflow. With the Sovereign switch on, the turn stays on this machine. The level comes from rules, dictionaries and a local name detector, and Qwen, running on llama.cpp, writes the answer. No provider is called, not even to classify. The receipt shows that the device answered.

**4:01 Review and isolation between users.** Review and isolation. Answers are drafts until a person approves them, and the verdict goes into a hash-chained audit log as ids and hashes, never text. Now I sign in as a second user. This user sees none of the first user's chats, and opening the first user's chat by its address does not show it. Sessions, vaults, files and receipts are scoped to each user.

**4:26 Failure 1: a hostile file.** Now failures. First, a hostile file. An executable is refused before it is opened. The user gets a clear message, and the turn carries on without the file.

**4:37 Failure 2: a dependency is down (fail closed).** Second, a dependency goes down. I stop the on-device model and ask a Sovereign question. The answer is an explicit refusal: no local model that may answer this turn is available, and it was not sent to the cloud lane. There is no silent fallback to a provider. That is fail closed. The readiness probe reports the device model as down, and when the model is started again the same probe reports ready.

**5:03 Failure 3: invalid input and overload.** Third, invalid input and overload. Five malformed requests each get a typed 400 error, never a 500. Then one user sends more than 120 calls in a minute. The calls over the limit get 429 with a Retry-After header, while a second user is still served.

**5:22 Failures, systematically: the attack battery.** Failures, systematically. The attack battery runs 73 cases against the running gateway: evasive layouts, prompt injection aimed at the classifier, another key naming a session, malformed bodies and hostile files, forty sessions at once, and a provider made unreachable. With a provider down, the turn is answered on this machine or refused. It is never sent on unmasked. All 73 pass on the final build. The first run, in November, found real leaks and crashes, which were fixed.

**5:55 Operations: metrics, alerts, traces.** Operations. Grafana shows request rate, error ratio, latency percentiles, lanes and guard hits, from Prometheus, with 18 alert rules. The availability panel is red, and that is honest: it counts this week's restarts and drills on a development laptop. Each turn also leaves one trace, with a span for each gateway stage. Spans carry levels and counts, never request text.

**6:23 Recovery and rollback.** Recovery and rollback. An encrypted backup is restored into a temporary folder, and the audit chain is verified. Releases are signed manifests, and deploying an earlier one is the rollback. The drill is in the log: back to the first release in 52 seconds. That drill also found a real defect. A second release could not be deployed until it was fixed on the 11th of December. Last, a crash drill: a gateway killed in the middle of a streamed answer. After the restart the request is closed as crashed, the audit chain verifies, and the retry is answered and linked to it.

**7:01 Tests and the CI gate.** Tests. Make check runs the formatter, the linter, mypy on every module, and the offline suite: unit tests, integration tests with fake providers, property tests and contract tests, plus a check of every result file. The same gate runs in GitHub Actions on every push, with a coverage floor, Semgrep, gitleaks, a vulnerability scan and a bill of materials.

**7:26 Results against the proposal's targets.** Results against the proposal's targets, on a frozen, held-out set of 1,000 requests. Met: every request at Confidential or above was recognised, 752 of 752. Restoration was exact. Masked answers scored 97.2 percent, against 95.7 for the unmasked baseline. The 95th percentile latency was 4.2 seconds, against a target of 20. And twenty sessions ran for thirty minutes with no errors. Not met: the proposal asked for no disclosure, and 31 of 3,613 values left this machine whole. Most were Arabic names written after an attached and. The rule was fixed, and 9 values still leave on those requests; that figure is post hoc. Arabic span recall was 98.3 percent, under the 99 percent target. False positives were 25 percent on the held-out set. Not built: image pixel redaction and the canary. Two targets need a pilot with users.

**8:32 What changed since the Initial Implementation.** What changed since the Initial Implementation. Then: one user, and Core42 saw every turn. Now: several users in Open WebUI, a model on the device, office files made by the agent, a sandboxed parser, a signed policy, tracing and alerts, the container with its egress proxy, signed releases and backups, the frozen evaluation set, and a wider CI gate. Rows marked not implemented fell from 17 to 5. The response table answers each weakness recorded for the Initial Implementation, and says which are still open.

**9:11 What is not built; close.** What is not built, said plainly: single sign-on, a secrets manager, the GPU host, image pixel redaction, and blind human reviewers. And the models are stand-ins. To sum up. Secure Hermes masks every model call on this machine, sends only tokens to the cloud model, restores the answer by code, and fails closed. Where a target is not met, the documents say so, with the evidence. Thank you.

## Showing it live instead

The same walkthrough can be given by hand: `make up`, `make obs-up` and `make demo-files`, then the
scenes above in order in Open WebUI at http://127.0.0.1:8090 (the sample files are in `var/demo`),
`make demo-failures`, `scripts/device_model.sh stop` and `start` for the second failure, and
Grafana on the port `make obs-up` prints.

| Symptom | What to do |
|---|---|
| Open WebUI says the model is unavailable | `make down && make up`; logs in `var/gateway.log`, `var/hermes-api.log`, `var/portal.log`, `var/webui.log` |
| Every answer is local, Open ones too | Check `config/policy.json` (`egress_enabled`) |
| Confidential answers are local, Open ones still go to the cloud model | The kill switch tripped (two severe guard hits in an hour); it reroutes only masked turns and a restart does not clear it. Reset it: `make kill-switch-reset` |
| A turn is not answered and says no local model may answer it | `/readyz` shows which part is down; `scripts/device_model.sh status`. The message says what was and was not sent (fail closed) |
| Grafana is empty | Send a few turns first; `make obs-verify` checks the whole chain |
