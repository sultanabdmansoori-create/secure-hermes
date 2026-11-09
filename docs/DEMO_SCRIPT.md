# Demo video script (about 8 minutes)

Before recording:

```bash
make up
```

Wait for "Secure Hermes is up", then open http://127.0.0.1:8080. Keep a terminal and `docs/DECISIONS.md` open. Use only the synthetic examples.

| Time | Show | Say |
|---|---|---|
| 0:00 | Architecture diagram (`docs/diagrams/components.png`) | The problem: staff want frontier models on confidential work, and the content must not leave. The idea: mask locally, reason globally, restore by code. Point out the trust boundary and the two lanes. |
| 0:45 | Portal, header lights | Hermes Agent, the gateway, NER and the local model are all ready. Hermes's only model provider is the gateway. |
| 1:15 | Send **Procurement memo (EN)** | The answer names the vendor, amount and approver. The "cheaper by" figure was computed **locally** from a `<calc:>` formula. |
| 2:00 | Receipt → **What the cloud model saw** | Every name, amount, codename, date and the IBAN is a token. Rank tags "(lower amount)" let the model compare without seeing values. Level Sensitive, cloud lane, cost about US$0.002. |
| 3:00 | Expand **Hermes system prompt, as sent** | Even the host name and home path in Hermes's own system prompt were masked. |
| 3:30 | Send **مذكرة (AR)** | Arabic works the same way: right-to-left, Arabic-Indic digits, Arabic names. |
| 4:15 | Send **Secret label** | Level Secret, **LOCAL** lane: nothing left. Policy keeps Secret local unless the data owner approves the task type. |
| 4:45 | Terminal: `curl -s localhost:8787/readyz` | Edit `config/policy.json`, set `"egress_enabled": false`, then send the EN memo again. It is answered locally: that is the kill switch. Set it back to `true`. |
| 5:45 | Terminal: `make test` | 216 offline tests in about 40 s. Mention the failure tests: classifier down, NER down, provider down, guard leak. |
| 6:15 | `docs/EVALUATION.md` table | 0 of 840 spans leaked; 100% restoration; utility ratio 1.00; p95 3.2 s; the load-test result. Describe the defects the evaluation found and how they were fixed. |
| 7:15 | `docs/DECISIONS.md` top table | Core42 and Foundry are stand-ins, and what that costs (third-party plaintext in the local lane). What isn't built yet. |
| 7:45 | close | Recap and next steps: on-prem local model, document pipeline, second vendor. |

After recording:

```bash
make down
```
