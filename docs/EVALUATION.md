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
| Unit | `make test` | Rules and checksums, Arabic normalisation, vault crypto and TTL, rank tags, value parsers, policy decisions and hot reload, labels, segmentation, audit hash chain and schema, egress transports (mocked HTTP), portal backend (mocked Hermes) | **216 passed** (offline, about 40 s incl. LibreOffice and Whisper tests) |
| Integration | (same run) | Full HTTP turn in-process with scripted Core42/Foundry fakes: masking, restore, streaming, tools, history, sessions | (included above) |
| Property | (same run) | Restore is identical for any chunking of any stream: 400 generated cases per run (30,000 once, after it found two edge cases, §2) | (included above) |
| Negative / failure | (same run) | Classifier down or invalid JSON, NER down, local model down → 503, provider 429/5xx/400/network, mid-stream failure, kill switch, guard leak, image input, tool limit, input cap, bad auth, bad session, malformed messages and tools, non-JSON | (included above) |
| Live | `make test-live` | Real GLiNER + Core42 + Foundry: round trip with no original in the payload, classifier confidence, Secret stays local | **3 passed** (36 s) |
| End-to-end, HTTP | `make smoke` (gateway running) | One English streamed and one Arabic non-streamed request through the HTTP server | **PASS / PASS** |
| End-to-end, stress | `make stress` (stack running) | Browser path without the browser: portal → Hermes agent (file tools) → gateway → cloud. 10 conversations (12 turns): tables, a CSV written then edited, Arabic, calculations, follow-ups, a 25-row register, prompt injection, Open, Secret, Sovereign. Checks completion, restored facts, leaks in every receipt, call count, lane, readable instructions | **12/12** sequential, **36/36** at concurrency 4, **0 leaks** (§5) |
| End-to-end, real Hermes | `make hermes-demo` | Hermes Agent v0.14 → gateway → GPT-6.1 Sol → restored answer in Hermes | **PASS** (see §4) |
| End-to-end, browser | `make up`, then http://127.0.0.1:8080 | Browser → portal → Hermes API server → gateway → GPT-6.1 Sol; English and Arabic examples; privacy receipt | **PASS** (screenshots in `docs/images/`) |
| Attachments | `make test` (`tests/test_attachments.py`) | Every file type, labels, limits, refused types, zip bombs, entity expansion, EXIF stripping, MCP path confinement, LibreOffice and Whisper | **54 of the 216** |
| Container | `docker compose build`; `docker run`, then `smoke.py --url :8788` | Image builds from the lock file; non-root, read-only root FS, healthy; EN and AR smoke tests | **PASS** (1.7 GiB RAM with GLiNER loaded) |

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

### Multi-turn masking consistency (found by the load-test pilot)

A 30-second pilot of the load test (4 sessions, multi-turn) sent 17 of 33 turns to the local lane. The cause was the kill switch:
- Twice, the guard's vault match found a person's name left unmasked in a turn and re-masked it.
- Each catch counted as a severe hit, and two in an hour trip the switch.

Root cause: GLiNER is context-dependent. It found the name in the memo but not in the model's restored answer resent as history. The value was in the vault, but the session-terms pass only knew values from *previous* turns.

Fix: every value detected anywhere in a request (or already in the vault) is masked in every message of that request (regression test `test_value_found_in_one_message_is_masked_in_all`). A replay of the same pattern (8 sessions × 3 conversations × 4 turns = 96 turns, in-process, real models) then gave:
- **96/96** turns on the cloud lane;
- **0** severe guard hits;
- 3 ordinary rescan re-masks;
- kill switch not tripped.

### Agent turns and the model's thinking (found in the portal, 2026-11-08)

Showing the model's reasoning (ADR-21) exposed three defects on one agent request: *weigh price against delivery time for two bids and save a decision brief as blue-falcon-brief.md*.

| Finding | Root cause | Fix | Effect |
|---|---|---|---|
| The agent wrote the brief, then rewrote it until the 8-call tool limit blocked the turn (52 s, no answer). Its reasoning: "the placeholders tool isn't working" | Hermes sends the model's earlier `write_file` call back in the history. The gateway re-masked it **with rank tags the model never wrote**, and the premium it had computed with `<calc:>` came back as a new `[AMOUNT_3]`. That extra amount also changed every rank in the user's memo to "rank n of 4" | ADR-22: no rank tags on the model's own turns; computed values are shown back as the model's formula, in its turns and in tool results, and are excluded from ranks. Tests `test_rank_tags_never_change_the_models_own_tool_call`, `test_computed_values_come_back_to_the_model_as_its_formula` | Same request: **one write and one edit, 22 s**, correct brief with real values |
| The model said the delivery dates were "unknown" | "14-month delivery" was proposed as a DATE and masked without a rank, so the model could not compare 14 and 10 months | A proposed DATE (local model or GLiNER) must name a month, a year or a numeric day/month; durations and relative days stay visible. Test `test_dates_need_a_month_year_or_numeric_day` | Answer weighs "four months earlier" against the AED 2,795,000 premium |
| The reasoning said "org3" instead of the vendor's name | The reasoning summariser paraphrases tokens | Display-only loose restore for the thinking, only for tokens in the session vault (ADR-21). Test `test_thinking_restores_paraphrased_tokens_for_display` | Thinking shows real names |

While these were fixed, the streaming-restore property test found two older edge cases: a hold-back could cut inside a word ("PERSON_1|PERSON" restored the first half, the whole text has no token) or inside a complete `<calc: [>` formula. Both are fixed with regression tests, and the property test then passed 30,000 generated cases.

**Run 3** (`results/eval-2026-11-08-run3-thinking/`, effort medium + reasoning summaries + the fixes above, no baseline): **0/840 leaked**, 100% answers and 24/24 strict comparisons, tokens 100% exact, p50/p95 **2.5 s / 3.3 s** (run 2: 2.4 s / 3.2 s; these single-turn questions rarely trigger reasoning), US$0.00062 per request. One Arabic item was rated SECRET by the classifier and answered locally (as in the held-out run).

### Guard rescan calibration (ADR-12)

`results/guard-calibration/rescan_sensitivity.txt` (96 EXP-1 items):

| Rescan setting | Correctly masked items with false hits | Injected misses caught (one PERSON/ORG/LOC unmasked per item) |
|---|---|---|
| Tokens blanked, threshold 0.4 | 96 / 96 | (not measured) |
| Tokens kept, 0.4 | 12 / 96 | 96 / 96 |
| **Tokens kept, 0.5 (chosen)** | **0 / 96** | **94 / 96** (EN 48/48, AR 46/48) |
| Tokens kept, 0.6 | 0 / 96 | 94 / 96 |

### Sustained load (NFR4)

`make load` (`scripts/loadtest.py`): 20 concurrent sessions, each a Hermes-style conversation:
- a memo, then up to three follow-ups that resend the growing history;
- then a new conversation with a new session;
- 1 request/s aggregate for 30 minutes, streamed over HTTP to the running gateway;
- gateway CPU and memory sampled every 10 s.

Output: `results/load-2026-11-08-nfr4/`.

| Measure | Result | Target |
|---|---|---|
| Duration; sessions; target rate | 30.3 min; 20 sessions; 1.0 req/s | 30 min; 20; 1 req/s |
| Requests sent; completed OK | 1818; **1818** | |
| Completed requests per second | **1.00** in every full minute (60–60 per minute over 29 full minutes); 0.999 over the whole wall clock including the final partial minute | ≥ 1.0 |
| Error rate | **0.00%** (none) | < 1% |
| End-to-end p50 / p95 / p99 / max | **2.8 / 4.0 / 5.1 / 24.2 s** (1 request over 20 s) | p95 ≤ 20 s |
| Time to first token p50 / p95 | 2.1 / 3.2 s | |
| p95 by turn (history grows) | turn 1: 3.2 s, turn 2: 3.6 s, turn 3: 3.9 s, turn 4: 4.8 s | |
| Lanes (completed) | 1816 cloud, 2 local | |
| Levels | CONFIDENTIAL 778, SENSITIVE 1040 | |
| Gateway memory (max RSS); mean CPU | 1919.2 MB; 52.3% of one core | |
| Max schedule lag | 4.17 s | |

**Result: NFR4 met** for this configuration.

What happened under load, from the gateway's audit DB:
- **Both local turns** were Core42 classification calls that failed (`classifier_unavailable`). The gateway failed closed and Core42 answered locally; the user saw an answer, not an error.
- **Guard activity:** 71 ordinary rescan re-masks, all ORG/PERSON/LOC, all non-severe, all passed. 0 severe hits; the kill switch never tripped. This is the multi-turn fix holding at scale. In the pilot before the fix, 2 severe hits tripped it within 30 seconds.
- **Latency grows with history:** p95 rose from 3.2 s on turn 1 to 4.8 s on turn 4.
- **One request took 24 s,** the only one over 20 s. GPT-6.1 Sol sent no first token within the 20 s limit, so the gateway retried as designed (§K) and the second attempt answered. Gateway log, 14:59:03: "attempt 1 failed: no first token in 20s"; `egress_record.attempts = 2`.
- **The next slowest (10 s)** was one slow first attempt. Local stages never exceeded 6.0 s; that was the Core42 classifier timeout on the two local turns.


## 2b. Attachments (FR2)

`make eval-attachments` (`scripts/evaluate_attachments.py`):
- **Data:** 48 EXP-1 memos (24 EN, 24 AR), each rendered into six formats, 288 files in all.
- **Pipeline:** each file is read by the document service (real parsers; real Core42 vision for images and scans), its text plus the question goes through the real gateway, and the payload that left is checked.
- **Output:** `results/attachments-2026-11-08/`.

| Format | Extraction recall EN / AR | Gold values in cloud payloads | Leaked | Answers correct | Read time p50 |
|---|---|---|---|---|---|
| Word (.docx) | 100% / 100% | 445 | **0** | 100% | 8 ms |
| PowerPoint (.pptx) | 100% / 100% | 412 | **0** | 100% | 4 ms |
| Excel (.xlsx) | 100% / 100% | 412 | **0** | 100% | 3 ms |
| PDF, text layer | 100% / 72% | 379 | **0** | 100% | 3 ms EN, 2.8 s AR |
| PDF, scanned | 99.6% / 75% | 412 | **0** | 100% | 2.8 s |
| Image (PNG) | 100% / 86% | 404 | **0** | 100% | 2.5 s |
| **All** | | **2,464** | **0** | | |

Reading the numbers:
- **Accuracy is counted only over values the extraction recovered.** A value the reader missed was never in the text, so it could neither leak nor be answered.
- **Arabic losses come from the local vision model misreading small rendered Arabic text.** For example, "هند المهيري" was read as "هذا المعهد". The test renders an 11-point font at about 216 dpi.
- **Arabic text-layer PDFs are read with vision too.** Their text layers here are in visual order, so they would extract reversed (see below).
- **This costs answer quality, never privacy:** the original value never appears in the payload.
- **Files read by vision get the most conservative classification.** Some went to the local lane: the classifier often rates a memo with an Emirates ID and IBAN as Secret.

Found while building attachments and the portal, each fixed with a regression test:

| Found by | Defect | Fix |
|---|---|---|
| Portal: a public question was answered locally | The classifier saw Hermes's system prompt (host name, home path with the user's name): Sensitive at 0.6 → raised to Secret | The classifier sees only the conversation; the system prompt is still masked, on Open turns too (ADR-18) |
| Portal: a file request returned nonsense | The local model proposed "approved" and "contract" as names; masked across the turn, the cloud model treated them as parties | Plausibility filter on model-proposed spans |
| Portal: after one Secret chat, every chat stayed local | One Hermes runtime used one gateway session | Per-conversation sessions (ADR-13) |
| Attachment pilot: Arabic PDF recall 77% | Visual-order text layer (presentation forms) extracts reversed | Such pages are read by the vision model |
| Tests: LibreOffice crash | Profile URI not percent-encoded (spaces in the macOS user name) | `Path.as_uri()` |
| Hermes demo: "no document tool" | `-t todo` restricted Hermes to one toolset and dropped MCP tools | Toolsets set in config only |
| Portal: unlabelled CSV shown as "Open" | The empty visual floor was reported as a level | Unlabelled files show no level; the gateway classifies |

## 3. Interpretation and limits of these numbers

- **The templates are easy.** The 96 memos come from 8 templates. The held-out run uses new values but the **same templates**, so it shows no over-fitting to specific names or amounts, not robustness to new document types. The architecture's frozen set (1,000 requests, with two blind reviewers for NFR2) has not been built.
- **Recall is measured on the payload,** so it counts what actually left. A gold span missed by the detectors is still counted as caught if another span happened to cover it. Precision (over-masking) is not measured. Templated text says little about it.
- **The fixes were found on the run-2 dataset.** Run 2 is therefore not an independent measurement; the held-out run is the fairer one. Both fixes are general rules (Arabic determiners; masking all occurrences), not value lists.
- **"Answer correct"** checks that every expected string appears after restoration (the EXP-1 metric). It does not judge fluency or reasoning quality.
  - One observed fluency defect: in the Arabic smoke test the masked apposition "[PERSON_1]، مدير المشتريات" came back as "خالد الشامسي ومدير المشتريات" ("… *and* the procurement director"), which reads as two people.
  - The architecture's optional local rewrite pass for Arabic agreement around restored names (§D step 8) is not built.
- **Latency is for a 2,000-character single turn** from a laptop to Core42 and Foundry over the internet. Multi-turn Hermes sessions with long histories will be slower, because detection runs on the whole history (cached per message).
- **The load test ran on one laptop.** The gateway, GLiNER (CPU) and the load generator shared one machine, and both model lanes were reached over the internet.
  - The test's conversations reuse the 96 synthetic memos.
  - Its numbers bound what one CPU process sustains. They are not the architecture's two-host pilot.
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

## 5. End-to-end stress test through the portal and the Hermes agent (2026-11-09)

The portal showed a failure the gateway-only evaluations cannot see. In Agent mode, "put the comparison in a table" ended with no answer after 37 s, 10 model calls and "491 masked". `scripts/stress.py` (`make stress`) drives the whole stack as the browser does: portal `/api/chat` → Hermes API server, with its file tools → gateway → GPT-6.1 Sol. Each turn is checked from the portal's stream and the gateway's receipts. The receipts now also carry the model's previous step as it went back out, so every outbound text is covered.

| Check | Meaning |
|---|---|
| completed | non-empty answer, no error |
| clean | no `[TYPE_n]` or `[withheld]` left in the answer |
| correct | the answer contains the expected restored facts and computed numbers |
| private | no sensitive value of the case appears in any text that left |
| bounded | at most N model calls for the turn, none refused by the gateway |
| lane | the expected lane. Local when cloud was expected counts as a safe fallback, not a failure |
| prompt | the agent's instructions reached the model readable (no "the [PERSON_1]") |

| Run | Build | Turns passed | Leaks | Model calls | p50 / p95 | Cost | File |
|---|---|---|---|---|---|---|---|
| Baseline | before ADR-23 | **4 / 12** | 0 | 26 | 4.9 s / 11.6 s | US$0.109 | `results/stress/20261109-185855.json` |
| Final, sequential | ADR-23 | **12 / 12** | **0** | 15 | 3.6 s / 7.6 s | US$0.061 | `results/stress/20261109-192432.json` |
| Final, concurrency 4 × 3 rounds | ADR-23 | **36 / 36** | **0** | 45 | 3.7 s / 12.2 s | US$0.182 | `results/stress/20261109-192521.json` |

The intermediate runs (`20261109-190749`, `-190925`, `-191250`, `-191419`) are the ones that found the last two defects in the table below.

What the stress test found, in order:

| Finding | Root cause | Fix (ADR-23) and test |
|---|---|---|
| Agent turn wrote a CSV, rewrote it 8 times, was refused on call 10, and showed an empty answer (the portal incident; baseline `coastal-file` turn 2) | The model's header came back masked as `[ORG_5],[AMOUNT_4],[ORG_6],[ORG_7]`, and "Winner" as `[PERSON_4]`. The model "fixed" it with new header words, which were masked again | Plausibility filter for statistical spans (generic nouns, lower-case phrases, amounts without numbers). Words the model wrote are not masked again. `test_model_own_words_are_not_masked_when_they_come_back`, `test_plausible_span_drops_generic_words_and_headers` |
| The agent's instructions reached the model as "restored for the [PERSON_1]", "If the [PERSON_1] asks" (seen in the portal's receipts) | "User home directory" in Hermes's system prompt was detected as a PERSON, and session-consistency masking then replaced every "user" | Same filter. `test_generic_words_keep_the_agent_instructions_readable` |
| A refused turn was an empty answer with spinning dots | The gateway answered 422 at the tool limit, and Hermes's streaming API reports agent errors as an empty `stop` | Last call at the limit runs with `tool_choice: none`. The portal explains an empty answer from the gateway's error code; the page no longer spins. `test_tool_limit_ends_with_an_answer_not_an_error`, `test_portal_explains_an_empty_answer` |
| "491 masked" for nine values | The page summed per-call span counts, and every call re-masks the whole history | Count distinct tokens that left |
| "Put … in a table" wrote a file at all | The portal's Agent prompt listed "table" among things to save as a file | Answer in chat (Markdown tables); write files only when asked |
| The injection refusal was shown three times, at US$0 | Foundry ends a filtered answer as `incomplete/content_filter`, which the gateway reported as `length`, so Hermes asked to continue twice | Report `content_filter`. `test_content_filter_is_not_reported_as_truncation` |
| "The winner bid **AED** 95.43% of the higher bid" | `<calc:>` prefixed a currency to any result over amounts | Money dimensions in the calculator: amount ÷ amount is a ratio. `test_calc_ratio_of_amounts_has_no_currency` |
| After the fixes above, the CSV edit still looped (9 calls, `patch` `[AMOUNT_6]` → `[AMOUNT_6]` 5 times) | Restored text was detected again: "AED 2,795,000" next to a "100" column read as one amount "AED 2,795,000,100", a token the model never wrote, which also shifted the rank tags to "rank 3 of 3" | **Echo memory:** each restored line is kept with the model's masked line and put back exactly when it returns, in the model's own call or in a tool result. `test_restored_csv_line_goes_back_exactly_as_the_model_wrote_it`. Same turn afterwards: **3 calls, 12 s**, every run |
| **Privacy:** a name, IBAN or Emirates ID at the start of a line in a JSON tool result left unmasked | Hermes returns tool results as JSON. In `…\nAisha Al Suwaidi` the escape's "n" is glued to the name, so word boundaries (session terms, `\b` rules, the guard's vault match) never matched. Hermes's file tools prefix lines (`     2|`, `+`), so the stress cases did not trip it, but the document reader's MCP result (`{"result": "…\n…"}`) can | Detectors and the guard read an offset-preserving view with JSON escapes blanked. The guard also decodes `\uXXXX` for its vault match. `test_values_after_a_json_newline_are_masked`, `test_a_value_hidden_in_unicode_escapes_keeps_the_turn_local` |

Other observations:
- Two concurrent conversations that write files **with the same name** overwrite each other, because one Hermes runtime has one workspace (intermediate run `20261109-190925`: 9 calls on 2 of 3 runs). The stress test now names each run's file. Per-conversation workspaces are not built (ADR-16 trade-off).
- The Arabic memo (with an Emirates ID) was rated Secret by the classifier and answered locally in 3 of 3 concurrent runs and 0 of 1 sequential runs. That is safe, but it costs the cloud model's quality on such turns (§3, run-to-run variance).
- The model's CSV leaves amounts with thousands separators unquoted (`AED 61,200,000` splits into columns). That is output quality, not masking.

After the fixes, the gateway-only evaluation was re-run on 16 EXP-1 items to check that the new span filters cost no recall (`results/eval-2026-11-09-quick16-adr23/`). Result: **0 / 176** gold spans leaked, recall 100%, tokens 49 / 49 exact, answers 100% (baseline 100%), p50 / p95 2.7 s / 3.8 s. The live tests (real GLiNER, Core42 and Foundry) pass 3 / 3.

```bash
make up
make stress        # sequential, then concurrency 4 × 3 rounds; about 3 minutes, about US$0.25
```
