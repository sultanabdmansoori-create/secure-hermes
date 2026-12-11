# How the Initial Implementation's demo video was made

These files produced the demo video of the **Initial Implementation** (`Secure_Hermes_Demo.mp4`,
submitted on 12 November 2026). They are kept for the history. The recorded demo of the final
build is made by the author live, following `docs/DEMO_SCRIPT.md`; nothing here generates it.

That video was produced on 12 November 2026, against the running stack (`make up`) with the real Core42 and Azure Foundry
endpoints. Nothing in it is mocked: every portal scene is the live system, and the two terminal
scenes replay the real, timed output of `make check` and `make adversarial` on the final build.

| File | Role |
|---|---|
| `scenes.json` | The narration script, one entry per scene (it follows `docs/DEMO_SCRIPT.md`) |
| `capture.py` | Runs a command and keeps each output line with its time (the terminal replays) |
| `build_pages.py` | The non-portal scenes: title card, architecture diagram, terminal replays, the session test, EVALUATION §0, the matrix, the close |
| `record.py` | Playwright drives the portal and the scene pages in headless Chrome and records the screen; it logs when each scene starts and when it waits for a model |
| `assemble.py` | Cuts the recording into scenes, fast-forwards only the waits for a model, aligns each scene to its narration, and joins them with ffmpeg |

**Disclosure.** The narration is a synthesized voice (ElevenLabs, a stock voice; not the
author's and not a clone of it), generated from `scenes.json` by Claude Code. Each clip was
transcribed locally with Whisper and compared with the script. The video's title card says so,
and `docs/AI_USAGE.md` declares it.

To reproduce (Playwright is not part of the project's dependencies):

```bash
uv venv /tmp/pw && VIRTUAL_ENV=/tmp/pw uv pip install playwright && /tmp/pw/bin/python -m playwright install ffmpeg
```

Then generate one narration clip per scene into `<work>/audio/<id>.mp3` with any text-to-speech
tool, list `<id> <seconds>` in `<work>/durations.txt`, and run, with the stack up:

```bash
python demo/capture.py "make check" <work>/term_check.json
python demo/capture.py "make adversarial" <work>/term_adv.json
python demo/build_pages.py . <work>/pages
/tmp/pw/bin/python demo/record.py <work> .
python demo/assemble.py <work> Secure_Hermes_Demo.mp4
```
