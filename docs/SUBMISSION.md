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
| 1 | Complete source code repository: source, configuration, dependencies, tests, deployment scripts | The repository (`09_Source_Code/` in the folder): `secure_hermes/`, `config/`, `deploy/`, `tests/`, `scripts/`, `requirements.lock`, `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `Makefile`, `.github/workflows/ci.yml` |
| 2 | Implementation report (8–15 pages, 9 sections) | `docs/IMPLEMENTATION_REPORT.md`; `docs/Secure_Hermes_Implementation_Report.pdf` / `.docx` (11 pages + appendices A and B) |
| 3 | Updated architecture diagram of the actual system | `docs/diagrams/components.png` (components, interfaces, trust boundary), `state-machine.png`, `sequence.png`; explained in `docs/ARCHITECTURE.md` |
| 4 | Proposal-to-implementation matrix | `docs/TRACEABILITY.md` (95 rows; Completed / Partial / Modified / Simulated / Not implemented); also report Appendix A |
| 5 | README and setup instructions | `README.md`: requirements, install, configuration, run, test, deployment options, troubleshooting |
| 6 | Testing and evaluation evidence | `docs/EVALUATION.md` (§0 final-build results; every run with its command and its file under `results/`); `tests/` (292 offline + 3 live) |
| 7 | Demonstration video (5–10 min) | `06_Demo_Video/` in the folder; shot list in `docs/DEMO_SCRIPT.md` |
| 8 | Contribution and AI-usage declaration | `docs/AI_USAGE.md`; also report Appendix B |

Supporting: `docs/DECISIONS.md` (every implementation decision, ADR-6 to ADR-28, and every
parameter with its reason); `experiments/` (the §L validation experiments submitted with the
architecture document); the architecture document itself (`10_Reference/` in the folder).

## Where each rubric criterion is evidenced

| Criterion | Points | Evidence |
|---|---|---|
| Alignment with proposal and architecture | 15 | TRACEABILITY.md (every item, status, evidence); report §2 (implemented requirements, deviations with justification, missing features with impact); DECISIONS.md |
| Functional completeness and correctness | 20 | Working stack (`make up`); end-to-end runs through the portal and the Hermes agent: stress 12/12 and 36/36, files in and out 22/22 and 21/21 (EVALUATION §5–§6); error handling: 106 failure-path tests, fail-closed design (report §3) |
| Code quality and engineering practice | 20 | Modular package (ARCHITECTURE.md code map); ruff clean with a documented rule set; typed exceptions and content-free logging; secrets only in `.env` (git-ignored, excluded from Docker builds); pinned `requirements.lock` and Hermes commit; CI workflow; commit history |
| Architecture, integration, technical decisions | 10 | ARCHITECTURE.md (interfaces, boundary table); DECISIONS.md (23 decisions with alternatives, evidence and trade-offs; parameters and why) |
| Testing, validation, performance | 15 | EVALUATION.md: unit / integration / property / failure / live tests, 87% coverage; privacy, utility, span precision, level accuracy (confusion matrix), latency, 30-minute load, cost; interpretation and limits (§8) |
| Reproducibility, deployment, documentation | 10 | README setup and troubleshooting; `make setup`, `make hermes-install`, `make up`, `make check`, `make evidence` (reruns every evaluation); Dockerfile and Compose; clean-room install and Linux container test results (EVALUATION §1) |
| Demonstration and defence | 10 | Video (`06_Demo_Video/`); DEMO_SCRIPT.md; AI_USAGE.md §3 lists what the author can explain and where |

## How to evaluate quickly

```bash
make setup && make hermes-install          # pinned dependencies and Hermes Agent v0.14.0
cp .env.example .env                        # add the Core42 and Azure Foundry keys and three random keys
make check                                  # lint + 292 offline tests, no keys needed (about 40 s)
make up                                     # gateway, Hermes, portal; open http://127.0.0.1:8080
make eval-quick                             # 16-item privacy/utility evaluation on the real models
```

Every value in the code, tests, data and results is synthetic.
