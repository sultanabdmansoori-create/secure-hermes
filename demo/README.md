# How the demo film was made

These scripts produced the recorded demo of the **final build** (`Secure_Hermes_Final_Demo.mp4`,
12 December 2026). `docs/DEMO_SCRIPT.md` lists what each scene shows and when. The film has two
kinds of scene:

- **Recorded live** (nine scenes, marked "recorded on the running system"): a script drives Open
  WebUI and Grafana in a browser, with the portal, Hermes Agent, the gateway, the on-device model
  and the real Core42 and Azure AI Foundry endpoints behind it. Nothing is mocked. The film shows
  the recording in a window, zooms on the part being described and puts notes beside it.
- **Drawn** (ten scenes): the title, the architecture, the deployment, the failure and recovery
  runs, the tests, the results and the close are animated pages. Their content is read from the
  system and the repository, not typed in: captured terminal output, result files, the files the
  agent wrote, the readiness probe's replies.

| File | Role |
|---|---|
| `scenes.json` | The narration, one entry per scene; also the text of the captions |
| `narrate.py` | Prints the text to speak (a few names respelled for the voice) and, once the audio clips exist, finds when each word is spoken (faster-whisper) so that the picture can follow the voice |
| `record.py` | Playwright drives Open WebUI and Grafana in Chrome and keeps the screen as frames with their times. Its actions are paced by the narration; it marks where it waited for a model and what to zoom on |
| `capture.py` | Runs commands and keeps each output line with its time, for the terminal scenes |
| `build_film.py` | The schedule of the scenes, the time map of each recording (waits shortened, never the answer), the captions, and `data.js` with everything the pages draw |
| `film/film.html`, `film.css`, `film.js` | The film itself: one 1920 x 1080 page. `seek(frame)` puts every animation, the recorded browser, the terminals and the captions at that frame |
| `render.py` | Takes one picture per frame in several browsers side by side, then lays the narration and the music under the picture with ffmpeg |

**What is real and what is edited.** Every live scene is the deployed system answering during the
recording. Two edits are made and both are shown: where the recording waited for a model or a
page, the film runs faster, and a badge gives the factor and the real time; and the camera zooms.
The terminal scenes show output captured on the same release, faster than it ran, and say so. One
scene stops the on-device model and starts it again. The two files shown after the first workflow
are the ones the agent wrote in it (the brief rendered with LibreOffice, the workbook read with
openpyxl).

**Disclosure.** The narration is a synthesized voice (ElevenLabs, voice "George") and the music
under it was generated with the same service; the narration text, with no name or key in it, was
sent to that service for this purpose at the author's instruction. The scripts, the pages and the
narration text were written with Claude Code. The title of the film says that the voice is
synthesized, and `docs/AI_USAGE.md` declares all of it.

To reproduce, with the stack and the observability stack up (`make up`, `make obs-up`,
`make demo-files`). Playwright and faster-whisper are not dependencies of the project:

```bash
uv venv /tmp/pw && VIRTUAL_ENV=/tmp/pw uv pip install playwright faster-whisper
```

```bash
W=/tmp/film; mkdir -p $W/audio $W/term
python demo/narrate.py $W --spoken          # the text of each clip; make $W/audio/<scene id>.mp3 with any voice
python demo/narrate.py $W --say             # or: clips from the macOS voice, with no outside service
/tmp/pw/bin/python demo/narrate.py $W       # when each word is spoken
/tmp/pw/bin/python demo/record.py $W .      # the nine live scenes (one scene: add its id)
python demo/capture.py $W/term/term_failures.json "make demo-failures"
python demo/capture.py $W/term/term_recovery.json "make backup" "make restore-drill" ".venv/bin/python scripts/release.py list" "make verify-release RELEASE=$(cat var/releases/CURRENT)" ".venv/bin/python -c \"import json; [print('PASS' if c['passed'] else 'FAIL', c['check']) for c in json.load(open('results/crash-recovery-2026-12-11.json'))['checks']]\""
python demo/capture.py $W/term/term_check.json "make check"
python demo/capture.py $W/term/term_ci.json "gh run list --branch main --limit 1" "gh run view <run id>"
python demo/build_film.py $W .
/tmp/pw/bin/python demo/render.py $W        # $W/Secure_Hermes_Final_Demo.mp4 and .srt
```

`render.py $W --stills s12+20` writes single frames, and opening `$W/film/film.html` in a browser
plays the film without sound (`?t=120` starts at two minutes). An optional `$W/music.mp3` is laid
under the narration.

`record.py` signs in to Open WebUI through its API with the admin account of `.env` and creates a
second, throw-away user; no password is typed on screen or printed. Earlier versions of the demo
(the recording of 11 December, and the Initial Implementation's video of 12 November) were made
with earlier versions of these scripts, which are in the Git history (commits `9401c3f` and
`a55ebe1`).
