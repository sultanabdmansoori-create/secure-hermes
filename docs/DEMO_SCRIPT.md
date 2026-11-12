# Demo video script (about 9½ minutes)

**The submitted video** (`06_Demo_Video/Secure_Hermes_Demo.mp4`, 7.9 minutes) follows this shot list. It
was recorded on 12 November 2026 by `demo/record.py` (Playwright driving the running portal against
the real models), with narration synthesized from `demo/scenes.json` (ElevenLabs, a stock voice);
see `demo/README.md`. A presenter recording it live can use the list below as it stands.

The video shows the working system end to end: browser → portal → Hermes Agent → Secure Hermes
gateway → cloud model, with files in and out, the local lane, failure handling, the tests and the
measured results. Every value on screen is synthetic.

## Before recording

```bash
make up            # gateway :8787, Hermes API server :8642, portal :8080 (about 30 s)
```

```bash
make demo-files    # synthetic files in var/demo: labelled Word memo, bids.csv, scan, photo, Arabic memo, tool.exe
```

- Open http://127.0.0.1:8080 and check the status dot at the bottom left says **Secure**.
- Start from an empty chat list (delete old chats in the sidebar).
- Keep a terminal in the repository, and `docs/EVALUATION.md`, `docs/TRACEABILITY.md` and `docs/diagrams/components.png` open.
- Use Agent mode unless a step says otherwise.

## Shot list

| Time | Show | Do and say |
|---|---|---|
| 0:00 | `docs/diagrams/components.png` | **The problem:** staff want a frontier model on confidential work, and the content must not leave. **The idea:** mask locally, reason globally, restore by code. Point out the trust boundary, the two lanes, and that Core42 and Azure Foundry are **stand-ins** for the on-prem model and the Anthropic/OpenAI APIs (ADR-6, ADR-7). |
| 0:45 | Portal home | Hermes Agent's only model provider is the gateway; only the gateway process holds the provider keys, not the portal and not Hermes's file reader (ADR-29). |
| 1:00 | Click **Award memo**, send | The answer is a table: winner, both amounts, and "cheaper by". Chips: **Confidential · Cloud · N masked · cost · time**. |
| 1:30 | **How was this built?** | Show exactly what GPT-6.1 saw: `[ORG_2]`, `[AMOUNT_1] (lower amount)`, `[PERSON_1]`, the IBAN as a token. The difference was computed **locally** from the model's `<calc:>` formula. This is the turn that failed before the stress test (ADR-23); it now takes about 3 s. |
| 2:15 | **+ Files & sources** → `var/demo/award-memo.docx` and `var/demo/bids.csv` | The chips show type, pages and the **Purview label** read from the file. Ask: *"Compare the bids and save a one-page decision brief as brief.md."* |
| 2:45 | Thinking panel | The model's reasoning, restored on this machine (ADR-21), and Hermes's tool steps (write_file) with ticks. |
| 3:15 | The file link under the answer, then **Library** | Open `brief.md`: it holds the **real** names and amounts. Hermes's tool wrote them; the cloud model only ever wrote tokens (ADR-20). |
| 3:45 | Upload `var/demo/scanned-award.pdf` and ask who approved the award | The scan is read by the local lane's vision model; pixels never reach the cloud model (ADR-17). |
| 4:15 | Click **مذكرة ترسية**, send | Arabic works the same way: right-to-left, Arabic names and Arabic-Indic digits. |
| 4:45 | Click **Secret briefing**, send | Chip: **Secret · Local**. The turn stayed on the local lane and nothing went to the cloud model; the policy keeps Secret local unless the data owner approves the task type (ADR-5). Say plainly: in this build the local lane is Core42, a hosted stand-in for the on-prem model, so Core42 received this text in clear (ADR-6). |
| 5:10 | Turn on **Sovereign**, ask the **Personal record** example | Answered on the local lane. Say plainly: in this build the local lane is Core42, a third-party stand-in, so only synthetic data is used. |
| 5:40 | Upload `var/demo/tool.exe` | Refused with a clear message, before anything is read or sent. |
| 6:00 | Terminal: `make check` | Lint (including docstrings and complexity), then 327 offline tests in about 40 s. Name the failure tests: classifier down or refused, NER down, provider down, guard leak, foreign session, kill-switch reset with a runtime key. |
| 6:30 | Terminal: `make adversarial` (or show its last result in `results/adversarial/`) | The attack battery: evasive layouts (fullwidth, zero-width, `[at]`/`[dot]`), injection at the classifier, another key naming the session, malformed bodies and hostile files, 40 sessions at once, Core42 and Foundry down. Say what its first run found (three 500s, two e-mail layouts that reached the cloud model) and that every attack now passes (ADR-31). |
| 7:00 | Terminal: open `tests/test_sessions.py`, the cross-runtime test | Explain one defence end to end: a session is scoped by the key that made it, so another runtime cannot restore its tokens (ADR-26). |
| 7:30 | `docs/EVALUATION.md` §0 | The final-build table: 0 leaked values in every run; utility ratio 1.00; p95 latency; 30-minute load at 1 req/s; the level confusion matrix. Then one finding: the level evaluation found Core42's filter refusing defence requests, which led to ADR-27. |
| 8:20 | `docs/TRACEABILITY.md` summary | What is Completed, Partial, Modified, Simulated and Not implemented, and the biggest gaps: no pixel redaction, no egress firewall, no OIDC, stand-in models. |
| 8:50 | Close | Recap, then next steps: an on-prem model to restore "content never leaves", image redaction, the network-level egress pin. Mention `make up-offline` for anyone without keys (simulated models, labelled as such). |

## If something goes wrong during recording

| Symptom | What to do |
|---|---|
| Status dot red | `make down && make up`; logs in `var/gateway.log`, `var/hermes-api.log` |
| Every answer is local, Open ones too | Check `config/policy.json` (`egress_enabled`). |
| Confidential answers are local, Open ones still go to the cloud model | The kill switch tripped automatically (two severe guard hits in an hour); it reroutes only masked turns. Reset it with the operator key: `curl -X POST -H "Authorization: Bearer $(grep ^SH_ADMIN_KEYS= .env \| cut -d= -f2)" http://127.0.0.1:8787/admin/kill-switch/reset`, or a gateway restart |
| A turn says Core42 is unavailable | Wait and retry; nothing was sent anywhere (fail closed) |

## After recording

```bash
make down
```
