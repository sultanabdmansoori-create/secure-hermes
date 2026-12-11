# How the demo video was made

These scripts produced the recorded demo of the **final build** (`Secure_Hermes_Final_Demo.mp4`,
11 December 2026). The video is a recording of the running system, not a slide show: a script
drives Open WebUI in a browser, with the portal, Hermes Agent, the gateway, the on-device model
and the real Core42 and Azure AI Foundry endpoints behind it. Nothing in it is mocked.
`docs/DEMO_SCRIPT.md` lists what each scene shows and when.

| File | Role |
|---|---|
| `scenes.json` | The narration, one entry per scene; also the text of the captions |
| `narrate.py` | One audio clip per scene (text to speech) and its length |
| `capture.py` | Runs commands and keeps each output line with its time, for the terminal scenes |
| `build_pages.py` | The scenes that are not the live front end: title, the architecture figure, terminal replays, the attack battery, EVALUATION §0, the matrix, the close. Their figures are read from the repository's documents and result files |
| `record.py` | Playwright drives Open WebUI, Grafana and the scene pages in headless Chrome and records the screen; it logs when each scene starts and when it waits for a model |
| `captions.py` | Cuts the narration into caption cues and draws them |
| `assemble.py` | Cuts the recording into scenes, fast-forwards only the waits for a model, aligns each scene to its narration, adds the caption strip, and joins everything with ffmpeg |

**What is real and what is edited.** Every front-end scene is the live system answering during
the recording; the only edit is that waiting for a model is fast-forwarded (the status line under
each answer shows the real time). The terminal scenes replay output captured on the same build
just before the recording, faster than real time; each says so on screen. One scene stops the
on-device model and starts it again. The two files shown in scene 4 are the ones the agent wrote
in scene 3, rendered with LibreOffice and openpyxl.

**Disclosure.** The narration is a synthesized voice, generated from `scenes.json`; the scripts
and the narration text were written with Claude Code. The title card of the video says so, and
`docs/AI_USAGE.md` declares it.

To reproduce, with the stack and the observability stack up (`make up`, `make obs-up`,
`make demo-files`). Playwright is not one of the project's dependencies:

```bash
uv venv /tmp/pw && VIRTUAL_ENV=/tmp/pw uv pip install playwright && /tmp/pw/bin/python -m playwright install ffmpeg
```

```bash
W=/tmp/demo-work; mkdir -p $W
python demo/narrate.py $W
python demo/capture.py $W/term_failures.json "make demo-failures"
python demo/capture.py $W/term_recovery.json "make backup" "make restore-drill" ".venv/bin/python scripts/release.py list" "make verify-release RELEASE=$(cat var/releases/CURRENT)" "grep -i -m 6 roll results/release-2026-12-11.log"
python demo/capture.py $W/term_check.json "make check"
python demo/capture.py $W/term_ci.json "gh run list --branch main --limit 1" "gh run view <run id>"
.venv/bin/python demo/build_pages.py . $W/pages
/tmp/pw/bin/python demo/captions.py $W
/tmp/pw/bin/python demo/record.py $W .
python demo/assemble.py $W Secure_Hermes_Final_Demo.mp4
```

`record.py` signs in to Open WebUI through its API with the admin account of `.env` and creates a
second, throw-away user; no password is typed on screen or printed. The video of the Initial
Implementation (12 November, the classic single-user page) was made with an earlier version of
these scripts, which is in the Git history (commit `a55ebe1`).
