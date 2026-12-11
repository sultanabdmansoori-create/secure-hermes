# Submission index: Final Implementation and Deployment

**Project:** Secure Hermes: Mask Locally, Reason Globally. A privacy gateway between Hermes Agent and cloud LLMs.
**Author:** Sultan Almansoori (one-person project) · MBZUAI, AI in Production · Final deliverable, December 2026.
**Repository:** https://github.com/sultanabdmansoori-create/secure-hermes (branch `main`). The repository is private; the submission folder holds a zip of it **with its Git history**.

Earlier deliverables: the Proposal and Architecture document (*Mask Locally, Reason Globally*,
25 October 2026) and the Initial Implementation (12 November 2026, commit `a55ebe1`).

## The required package (brief §6)

The submission folder is numbered as the brief numbers the package. `make submission` builds it
from the committed repository.

| # | Required item | In the submission folder | In the repository |
|---|---|---|---|
| 1 | Source repository with Git history | `01_Source_Repository/`: a zip of the repository at the submitted commit with its `.git` folder, and `REPOSITORY.txt` (URL, commit, date, number of commits) | the repository itself |
| 2 | Implementation report | `02_Implementation_Report/` | `docs/final-report/` (written by the author without AI writing tools, as the brief requires) |
| 3 | Final architecture diagram | `03_Final_Architecture_Diagram/`: `architecture.png` and `.svg`, the three supporting diagrams, and `Architecture_As_Deployed.pdf` | `docs/diagrams/architecture.png` (drawn by `docs/diagrams/architecture.py`), `docs/ARCHITECTURE.md` |
| 4 | Proposal-to-implementation traceability matrix | `04_Proposal_to_Implementation_Matrix.pdf` | `docs/TRACEABILITY.md`: §0 what changed since the Initial Implementation, §0b the response table, §1–§12 the 97 rows |
| 5 | README and setup instructions | `05_README_Setup_and_Usage.pdf` | `README.md` |
| 6 | Testing and evaluation evidence | `06_Testing_and_Evaluation/` | `docs/EVALUATION.md` (§0: the final build against the proposal's targets, met or not met), `tests/`, `results/` |
| 7 | Recorded demo | `07_Demo/` (the recording and `Demo_Script.pdf`) | `docs/DEMO_SCRIPT.md` |
| 8 | Contribution and AI-usage declaration | `08_Contribution_and_AI_Usage_Declaration.pdf` | `docs/AI_USAGE.md` |

Reference material is in `09_Reference/`: every implementation decision with its reason and cost
(`docs/DECISIONS.md`, ADR-6 to ADR-41) and the architecture document as submitted.

## Where each requirement of the brief is met

| Brief | Requirement | Where |
|---|---|---|
| §4.1 | Updated traceability matrix with status and evidence | `docs/TRACEABILITY.md`: 97 rows, each Completed, Modified, Partial, Simulated or Not implemented, with the code, test or result file that shows it |
| §4.1 | Response to feedback | `docs/TRACEABILITY.md` §0b: each point raised on the Initial Implementation, what changed, the evidence, and whether it is still open |
| §4.1 | Unimplemented features and their impact | The table "Not implemented or not met, with impact" below; in the matrix, the "Deviation and impact" column of §1 and §3 and the evidence column of every Partial and Not implemented row |
| §4.2 | Core features operational, end to end | `make up` starts the whole system; `make smoke`, `make scenarios`, `make stress`, `make e2e-artifacts` exercise it through the front end, the agent and the gateway (EVALUATION §0, §5, §6, §6c) |
| §4.2 | Invalid input handled | Typed 4xx for every malformed request and file; `tests/test_failure_paths.py`, `tests/test_gateway.py`, `tests/test_attachments.py`; the malformed family of `make adversarial`; `make demo-failures` |
| §4.2 | External dependencies | README "Requirements" and "Install and configure"; `config/models.json` names the three model deployments |
| §4.2 | Mocked or simulated components | The table "Mocked, simulated and stand-in components" below; the callout at the top of the README (which model receives what); ARCHITECTURE "The deployed system" |
| §4.3 | Readability, modularity, documentation | ARCHITECTURE "Code map" (59 files, one responsibility each); a docstring on every public module, class and function and a complexity limit of 15, both enforced by ruff in CI; mypy on every module |
| §4.3 | Error handling | README "Failure behaviour" (a table of every failure and what the turn does); typed `SH_` error codes; ADR-41 |
| §4.3 | Configuration and security | `.env.example`, `config/policy.json` (signed, hot-reloaded), `config/models.json`; provider keys only in the gateway process (ADR-29); no credentials in the repository (gitleaks in CI, `tests/test_results_hygiene.py`) |
| §4.3 | Pinned dependencies | `requirements.lock`, `requirements-runtime.lock` (with hashes), `requirements-semgrep.lock`; the base image by digest; Hermes by commit; CI actions by commit; model files by SHA-256 |
| §4.3 | Version control; tests in CI | 88 commits up to the final code, 40 of them at the Initial Implementation (`git log`); `.github/workflows/ci.yml` on every push, green on the final code (run 48688276805, commit `681f51a`) |
| §4.4 | Final architecture diagram of the deployed system | `docs/diagrams/architecture.png`; `docs/ARCHITECTURE.md` (deployment table, trust boundary, what crosses each boundary, state machine, sequence, capacity and scaling) |
| §4.5 | Unit, integration, end-to-end, failure-case tests | EVALUATION §1 lists every test file and what it covers; failure cases: `tests/test_failure_paths.py`, `tests/test_egress.py`, `tests/test_device_model.py`, `tests/test_sh_docs.py`; end to end: `scripts/scenarios.py`, `stress.py`, `e2e_artifacts.py`, `adversarial.py` |
| §4.5 | Performance | EVALUATION §0 and §4: latency percentiles, a 30-minute load test at 20 sessions, a 40-session burst |
| §4.5 | Model evaluation | EVALUATION §2, §7, §7b, §7c: leaks, span recall and precision, level accuracy, utility against an unmasked baseline, on templated sets and on a frozen held-out set of 1,000 requests |
| §4.5 | Results against the proposal's targets, met or not, and why | EVALUATION §0, first table: one row a target, with "Met", "Not met" or "Not measurable here" and the reason |
| §4.6 | Reproducible deployment | README "Install and configure" and "Run it" (`make setup`, `make models`, `make hermes-install`, `make up`); `make clean-room` installs and checks a clean copy; `make docker` for the container option; `make evidence` reruns the evaluations |
| §4.6 | Health checks, logging, monitoring | `/healthz`, `/readyz`; content-free JSON logs; `/metrics`; `make obs-up` (collector, Prometheus with 18 alert rules, Alertmanager, Grafana, Tempo, Loki), checked live by `make obs-verify` |
| §4.6 | Rollback and recovery | Signed release manifests and `make deploy RELEASE=<id>` (three releases signed, verified and deployed in turn on 11 December, with a rollback in 52 s: `results/release-2026-12-11.log`); `make backup` and `make restore-drill`; crash recovery of turns in flight; the kill switch (README "Releases, rollback and backups", "Failure behaviour") |
| §4.6 | README: install, configure, deploy, test, examples, troubleshooting | `README.md`, in that order |
| §5 | AI-assisted development: understanding, verification, transparency | `docs/AI_USAGE.md`: tools and how their output was checked; 114 defects found in generated code and how each was fixed; what the author can explain, component by component |

## Not implemented or not met, with impact

| What the proposal specified | State in this build | Impact |
|---|---|---|
| NFR1: no disclosure in 1,000 held-out requests | **Not met**, measured twice on the frozen set: 86 values on the first pass, 31 on the final build (EVALUATION §7c) | On the final build 25 Arabic names written after an attached "and" and 6 place names left the machine in masked requests. Each pass led to one fix, measured post hoc only (on the affected requests, 17 values left after the first fix by the corrected checker, which the run reported as 5, and 9 after the second); the set is no longer held out for those two rules. Not acceptable for real Sensitive data without a new, larger held-out test |
| FR2 and G3 on the frozen set: span recall ≥ 99% per language; false positives ≤ 10% | **Met in English (99.7%), not in Arabic (98.3% held out; 99.7% after the fix, post hoc)**; 25% of masked values are not sensitive | Some Arabic values leave unmasked (the row above). Over-masking makes the masked text harder for the cloud model to read, most of all in Arabic and on public requests that were raised; answers stayed at 97% correct |
| FR2: pixel redaction of images (faces, stamps, signatures) | **Not implemented.** Images become text on the local lane; pixels never go to the cloud model | The cloud model reasons from a transcription and a description, not from the image; by default the local lane's vision model (Core42) sees the pixels |
| FR5: network-level enforcement for Hermes | **Partial.** Enforced by configuration and by Hermes holding no provider key; the Compose network rule is verified, but `make up` runs on the host | A user with shell access on this host could point Hermes at a provider directly; there is no managed config lock (Hermes v0.14 has none) |
| On-prem local model as the whole local lane | **Modified.** Built and measured (`SH_LOCAL_LANE=device`), not the default: too slow on a laptop (local stages p95 8.0 s against a target of 6 s) | By default Core42 classifies every turn that is not Sovereign and Foundry `gpt-5.6-sol` answers Secret turns, both from plaintext (ADR-6, ADR-40) |
| NFR5 (availability in a pilot), NFR8 (task time against manual redaction) | **Not implemented; not measurable here.** Both need a pilot with users | No evidence on availability over weeks or on productivity; the probes, SLO rules and dashboard exist and ran live |
| NFR2: two blind human reviewers | **Partial.** Scored automatically and by two LLM judges | Fluency and reasoning quality are not judged by people |
| OpenBao (secrets, key wrapping) | **Not implemented.** Secrets in a git-ignored `.env`; keys as 0600 files | Keys are not wrapped or rotated by a secrets service |
| GPU plan, vLLM, twelve services on a GPU host | **Not implemented / Modified.** One gateway process, llama.cpp on the laptop's GPU | The capacity analysis of the proposal is untested; ARCHITECTURE "Capacity and scaling" says what one host carries |
| Canary releases; alert receivers; image build in CI | **Missing** from otherwise built parts | A release is all-or-nothing; no alert reaches a person; the Docker image is built and verified locally only |

## Mocked, simulated and stand-in components

| Component | What stands in for it | Where it is labelled |
|---|---|---|
| Cloud reasoning model (Claude Sonnet 5.5, GPT-6.1 Sol as SaaS APIs) | Real models on a managed endpoint: Azure AI Foundry `gpt-6.1-sol`, fallback `gpt-5.6-sol` (ADR-7) | Matrix row "7 Reason" (**Simulated**); `config/models.json`; every receipt names the model |
| On-prem local model (Qwen3.5-9B on vLLM, L40S) | Core42 `gpt-4o` (classification, vision) and Foundry `gpt-5.6-sol` (Secret answers), both real and both third parties; Qwen3.5-9B on llama.cpp on this machine for Sovereign and fail-closed turns (ADR-6, ADR-33, ADR-40, ADR-41) | README callout; matrix rows ADR-4, vLLM, "Local model"; the model id of every local answer (`local:core42:`, `local:foundry:`, `local:device:`) |
| Both providers, for evaluators without keys | Offline mode (`SH_OFFLINE=1`, `make up-offline`): deterministic simulations in `secure_hermes/offline.py` (ADR-30) | `/readyz` `"mode": "offline"`, the start-up log, the status line and every answer; no evaluation result uses it |
| Providers, the device model, Hermes and ClamAV in the offline test suite | Fakes in `tests/conftest.py` and per test file (scripted classifier, detector, egress, device model, a fake `clamd`) | EVALUATION §1 names the kind of each test file; the three live tests and every evaluation script use the real services |
| OPA policy bundle, Keycloak, OpenBao, PostgreSQL | A JSON policy with signatures, Open WebUI's local accounts, files, SQLite (ADR-8, ADR-9, ADR-32) | The matrix rows of each, as **Modified** or **Not implemented** |

Nothing else is mocked: every number in `docs/EVALUATION.md` comes from the real gateway, the real
Hermes Agent, the real model endpoints and the on-device model, on synthetic data.

## How to evaluate quickly

Without provider keys (simulated models, everything else real; ADR-30):

```bash
make setup
```

```bash
make check
```

```bash
make models && make hermes-install && make up-offline
```

`make check` runs lint, mypy and the 892 offline tests in under two minutes and needs no key
or network model. `make up-offline` serves http://127.0.0.1:8080 with models that are labelled
as simulated.

With the Core42 and Azure Foundry keys in `.env`:

```bash
make up
```

```bash
make smoke
```

```bash
make demo-failures
```

```bash
make adversarial
```

Open http://127.0.0.1:8090 (Open WebUI, several users) or http://127.0.0.1:8080 (the classic
page). Every value in the code, tests, data and results is synthetic.
