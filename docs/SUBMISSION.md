# Submission index

**Project:** Secure Hermes: Mask Locally, Reason Globally. A privacy gateway between Hermes Agent and cloud LLMs.
**Author:** Sultan Almansoori · MBZUAI, AI in Production · Implementation deliverable, November 2026.
**Repository:** https://github.com/sultanabdmansoori-create/secure-hermes (branch `main`).

The submission is the repository plus the supporting documents below. In the submission folder,
every document is also a PDF, and the source code is a zip of the repository at the submitted
commit.

## The required package (brief §4)

| # | Required artifact | Where |
|---|---|---|
| 1 | Complete source code repository: source, configuration, dependencies, tests, deployment scripts | The repository (`09_Source_Code/` in the folder): `secure_hermes/`, `config/`, `deploy/`, `tests/`, `scripts/`, `requirements.lock`, `requirements-runtime.lock`, `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `Makefile`, `.github/workflows/ci.yml` |
| 2 | Implementation report (8–15 pages, 9 sections) | `docs/IMPLEMENTATION_REPORT.md`; `docs/Secure_Hermes_Implementation_Report.pdf` / `.docx` (13 pages of body, then appendices A and B) |
| 3 | Updated architecture diagram of the actual system | `docs/diagrams/components.png` (components, interfaces, trust boundary), `state-machine.png`, `sequence.png`; explained in `docs/ARCHITECTURE.md` |
| 4 | Proposal-to-implementation matrix | `docs/TRACEABILITY.md` (97 rows; Completed / Partial / Modified / Simulated / Not implemented); also report Appendix A |
| 5 | README and setup instructions | `README.md`: requirements, quick start without keys, install, configuration, run, test, deployment options, troubleshooting |
| 6 | Testing and evaluation evidence | `docs/EVALUATION.md` (§0 final-build results; every run with its command and its file under `results/`); `tests/` (327 offline + 3 live); `results/` |
| 7 | Demonstration video (5–10 min) | `06_Demo_Video/Secure_Hermes_Demo.mp4` in the folder (1080p, 7.9 minutes): the live system end to end, the tests, the adversarial test and the results. Narration is a synthesized voice and the walkthrough was recorded automatically (stated on its title card; `demo/README.md`, `docs/AI_USAGE.md`). Shot list: `docs/DEMO_SCRIPT.md` |
| 8 | Contribution and AI-usage declaration | `docs/AI_USAGE.md`; also report Appendix B |

Supporting: `docs/DECISIONS.md` (every implementation decision, ADR-6 to ADR-31, and every
parameter with its reason); `experiments/` (the §L validation experiments submitted with the
architecture document); the architecture document itself (`10_Reference/` in the folder).

## Where each rubric criterion is evidenced

| Criterion | Points | Evidence |
|---|---|---|
| Alignment with proposal and architecture | 15 | TRACEABILITY.md (97 rows: every requirement, decision, component, interface and commitment, with status and evidence; FR1, NFR1, NFR2 and tool authorisation marked Partial where the stated target was not shown); report §2 (implemented requirements, deviations with justification, missing features with impact); DECISIONS.md (ADR-6 to ADR-31) |
| Functional completeness and correctness | 20 | Working stack (`make up`, or `make up-offline` without keys); end-to-end runs through the portal and the Hermes agent: stress test and files in and out (EVALUATION §5–§6); robustness: the adversarial test, 64 attacks on the running gateway, all passing after the fixes it led to (§6b); fail-closed design (report §3) |
| Code quality and engineering practice | 20 | Modular package (ARCHITECTURE.md code map); ruff clean, including docstrings on every public definition and a complexity limit, enforced in CI; typed JSON errors and content-free logging; secrets only in `.env` and only in the gateway process (ADR-29); pinned locks, base image digest, Hermes commit and CI actions; commit history |
| Architecture, integration, technical decisions | 10 | ARCHITECTURE.md (diagram of the system as built, interfaces, boundary table); DECISIONS.md (26 implementation decisions with evidence and trade-offs; every parameter and why) |
| Testing, validation, performance | 15 | EVALUATION.md: 327 offline tests listed per file with what each covers, 3 live tests, 89% coverage (`results/coverage-2026-11-12.txt`); privacy with whole and partial leak checks and a 95% upper bound, utility against an unmasked baseline, span precision, level accuracy (confusion matrix), latency, 30-minute load, cost, adversarial; interpretation and limits (§8) |
| Reproducibility, deployment, documentation | 10 | README: quick start without keys (offline mode), setup, configuration, run, test, deployment, troubleshooting; `make clean-room` (a clean copy installed and checked, log in `results/`); `make evidence` reruns every evaluation; Dockerfile and Compose |
| Demonstration and defence | 10 | Video (`06_Demo_Video/`); DEMO_SCRIPT.md; AI_USAGE.md §3 lists what the author can explain and where |

## How to evaluate quickly

Without provider keys (simulated models, everything else real; ADR-30):

```bash
make setup            # pinned dependencies; .env with random local keys
make check            # lint + 327 offline tests, no keys or network models needed (about 40 s)
make models           # GLiNER and Whisper, once (about 2 GB)
make hermes-install   # Hermes Agent v0.14.0 at its pinned commit
make up-offline       # gateway, Hermes, portal with SIMULATED models; open http://127.0.0.1:8080
```

With the Core42 and Azure Foundry keys in `.env`:

```bash
make up               # the real models; open http://127.0.0.1:8080
make eval-quick       # 16-item privacy/utility evaluation on the real models
make adversarial      # the attack battery against the running gateway
```

Every value in the code, tests, data and results is synthetic.
