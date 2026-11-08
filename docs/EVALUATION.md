# Testing and evaluation evidence

All numbers below come from files in `results/` and can be reproduced with the commands shown.
Every dataset is synthetic (`experiments/make_dataset.py`); no real person, entity or account
appears anywhere.

Environment (2026-11-08):
- Hardware: MacBook Pro, Apple M4 Max, 36 GB.
- Software: Python 3.12.11; GLiNER 0.2.29 on CPU.
- Local lane: Core42 `gpt-4o` and `gpt-5.1`, in the UAE.
- Cloud lane: Azure AI Foundry `gpt-6.1-sol` (reasoning effort low), with `gpt-5.6-sol` as fallback.
- Policy `2026.11.08-dev`.

## 1. Automated tests

| Suite | Command | What it covers | Result |
|---|---|---|---|
| Unit | `make test` | Rules and checksums, Arabic normalisation, vault crypto and TTL, rank tags, value parsers, policy decisions and hot reload, labels, segmentation, audit hash chain and schema, egress transports (mocked HTTP) | **84 passed** (offline, about 2 s) |
| Integration | (same run) | Full HTTP turn in-process with scripted Core42/Foundry fakes: masking, restore, streaming, tools, history, sessions | (included above) |
| Property | (same run) | Restore is identical for any chunking of any stream: 400 generated cases | (included above) |
| Negative / failure | (same run) | Classifier down or invalid JSON, NER down, local model down → 503, provider 429/5xx/400/network, mid-stream failure, kill switch, guard leak, image input, tool limit, input cap, bad auth, bad session, malformed messages and tools, non-JSON | (included above) |
| Live | `make test-live` | Real GLiNER + Core42 + Foundry: round trip with no original in the payload, classifier confidence, Secret stays local | **3 passed** (36 s) |
| End-to-end, HTTP | `make smoke` (gateway running) | One English streamed and one Arabic non-streamed request through the HTTP server | **PASS / PASS** |
| End-to-end, real Hermes | `make hermes-demo` | Hermes Agent v0.14 → gateway → GPT-6.1 Sol → restored answer in Hermes | **PASS** (see §4) |

## 2. Quantitative evaluation on the EXP-1 set

`python scripts/evaluate.py` runs each item through the production state machine (`Gateway.prepare` + `execute`):
- every item uses its own session;
- privacy is checked on **the exact payload that left**: a gold span "leaks" if its value appears in it;
- utility is compared with an **unmasked baseline**, the raw memo sent to the same cloud model.

| Metric (gate) | Target | Run 2: EXP-1 set (seed 20261025) | Held-out set (seed 20261108) |
|---|---|---|---|
| Items (EN / AR) | | 96 (48 / 48) | 96 (48 / 48) |
| Gold spans in cloud payloads leaked (G2, NFR1) | 0 | **0 / 840** | **0 / 829** |
| Requests with any leaked span | 0 | **0 / 96** | **0 / 95** |
| Span recall measured on the payload (G3) | ≥ 99% | **100%** EN and AR | **100%** EN and AR |
| Tokens restored exactly; withheld (G4) | 100%; 0 | **322 / 322; 0** | **324 / 324; 0** |
| Answer contains every expected value | | **100%** (baseline 100%) | **100%** (baseline 100%) |
| Strict "which offer is lower" (24 items) | | **24 / 24** (baseline 24 / 24) | **24 / 24** |
| Utility ratio vs unmasked (G5, NFR2) | ≥ 0.90 | **1.00** | **1.00** |
| Lanes | | 96 cloud | 95 cloud, 1 local (classifier said SECRET; answered correctly) |
| Levels | | 55 Confidential, 41 Sensitive | |
| End-to-end p50 / p95 (NFR3) | p95 ≤ 20 s | **2.4 s / 3.2 s** | **2.4 s / 3.7 s** |
| Local stages p95 (sanitize + guard) | ≤ 6 s | **0.92 s** | **1.17 s** |
| Cloud time to first token p95 | ≤ 5 s | **2.1 s** | **2.2 s** |
| Cost per cloud request (NFR6) | < US$0.08 | **US$0.00062** | **US$0.00063** |
| Throughput at concurrency 4 / 8 | ≥ 1 req/s | **1.58 / 2.93 req/s** | 1.51 req/s |
| Audit hash chain valid | | yes | yes |

Commands:

```bash
.venv/bin/python scripts/evaluate.py --concurrency 4 --out results/eval-2026-11-08-run2
```

```bash
.venv/bin/python experiments/make_dataset.py --seed 20261108 --out results/heldout/heldout_seed20261108.jsonl
```

```bash
.venv/bin/python scripts/evaluate.py --data results/heldout/heldout_seed20261108.jsonl --out results/eval-2026-11-08-heldout
```

```bash
.venv/bin/python scripts/evaluate.py --concurrency 8 --no-baseline --out results/eval-2026-11-08-load-c8
```

### What the first run found, and what changed

Run 1 (`results/eval-2026-11-08-run1-before-fixes/`) leaked nothing (0/832). It still exposed two defects:

| Finding in run 1 | Root cause | Fix | Effect in run 2 |
|---|---|---|---|
| Arabic strict comparison 5/12 (baseline 12/12); overall utility 0.958 | The Arabic head-noun rule masked the *question*. "أي شركة قدمت العرض الأقل" became "أي [ORG_3]", and the model replied that the question was unclear. | A head noun after a determiner ("أي", "كل", "هذه", with attached و/ب/ل prefixes) is not a name. Regression test `test_arabic_head_noun_after_determiner_is_not_a_name`. | 12/12; utility 1.00 |
| 1 English item went local, logged as a *severe* guard hit | A guard re-mask masked only the offset it found, so the same word elsewhere then matched the vault. This could have counted toward the kill switch. | Re-mask every occurrence in every segment. Regression test `test_guard_remask_covers_every_occurrence`. | 0 guard-forced local turns |

An earlier pilot (8 items) found a third defect. Blanking tokens before the guard's NER rescan made GLiNER label role titles ("Director of Procurement") as people, so every English turn went local. The calibration that set the rescan design is below.

### Guard rescan calibration (ADR-12)

`results/guard-calibration/rescan_sensitivity.txt` (96 EXP-1 items):

| Rescan setting | Correctly masked items with false hits | Injected misses caught (one PERSON/ORG/LOC unmasked per item) |
|---|---|---|
| Tokens blanked, threshold 0.4 | 96 / 96 | (not measured) |
| Tokens kept, 0.4 | 12 / 96 | 96 / 96 |
| **Tokens kept, 0.5 (chosen)** | **0 / 96** | **94 / 96** (EN 48/48, AR 46/48) |
| Tokens kept, 0.6 | 0 / 96 | 94 / 96 |

## 3. Interpretation and limits of these numbers

- **The templates are easy.** The 96 memos come from 8 templates. The held-out run uses new values but the **same templates**, so it shows no over-fitting to specific names or amounts, not robustness to new document types. The architecture's frozen set (1,000 requests, with two blind reviewers for NFR2) has not been built.
- **Recall is measured on the payload,** so it counts what actually left. A gold span missed by the detectors is still counted as caught if another span happened to cover it. Precision (over-masking) is not measured. Templated text says little about it.
- **The fixes were found on the run-2 dataset.** Run 2 is therefore not an independent measurement; the held-out run is the fairer one. Both fixes are general rules (Arabic determiners; masking all occurrences), not value lists.
- **"Answer correct"** checks that every expected string appears after restoration (the EXP-1 metric). It does not judge fluency or reasoning quality.
  - One observed fluency defect: in the Arabic smoke test the masked apposition "[PERSON_1]، مدير المشتريات" came back as "خالد الشامسي ومدير المشتريات" ("… *and* the procurement director"), which reads as two people.
  - The architecture's optional local rewrite pass for Arabic agreement around restored names (§D step 8) is not built.
- **Latency is for a 2,000-character single turn** from a laptop to Core42 and Foundry over the internet. Multi-turn Hermes sessions with long histories will be slower, because detection runs on the whole history (cached per message).
- **No sustained load test.** NFR4 (20 sessions, 1 req/s for 30 min) was not run. Concurrency 4 and 8 were measured for 96 requests each.
- **Cost covers the cloud lane only.** Core42 calls are not priced (stand-in for owned hardware).
- **Run-to-run variance:** run 1 and run 2 differ by less than 1 s in p95 latency. Classifier levels varied for a few items (Confidential vs Sensitive) at temperature 0, which is expected from a hosted model.

## 4. End-to-end with the real Hermes Agent

`make hermes-demo` runs Hermes Agent v0.14.0 in an isolated `HERMES_HOME`. Its only provider is the gateway. It asks the procurement-memo question from the README. Recorded on 2026-11-08:

```
Oryx Gate Facilities won the contract for AED 58,405,000. Aisha Al Suwaidi, Director of Procurement,
approved it on 27 July 2027. It was cheaper than Desert Pearl Systems's bid by AED 2,795,000.

request_id              level      level_source  decision       model_id     tok_in  tok_out  usd
01a1ba9251bf80c4e37ad7  SENSITIVE  classifier    MASKED_EGRESS  gpt-6.1-sol  747     66       0.00215
```

GPT-6.1 Sol never saw a name, amount, date or IBAN. The "AED 2,795,000" difference was computed locally from a `<calc: [AMOUNT_2] - [AMOUNT_1]>` formula the model wrote.
