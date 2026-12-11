"""Captions for the demo video: the narration of each scene cut into short cues, and one image a cue.

    python demo/captions.py <work>

Writes <work>/captions/<scene>_<n>.png (1920 x 100, drawn by headless Chrome so wrapping and fonts
match the pages), <work>/captions.json (scene -> [[start, end, file], ...], seconds from the start
of the scene's narration) and <work>/captions.srt is written later by assemble.py, which knows
where each scene lands in the final video. A cue's share of its clip is its share of the letters.
"""

import asyncio
import html
import json
import re
import sys
from pathlib import Path

from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
WORK = Path(sys.argv[1])
DUR = {line.split()[0]: float(line.split()[1]) for line in (WORK / "durations.txt").read_text().splitlines()}
LIMIT = 118  # letters in a cue: two lines of the strip

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
body { margin:0; width:1920px; height:100px; background:#0f172a; color:#f8fafc; display:flex; align-items:center;
  font: 25px/1.3 -apple-system, "Inter", "Segoe UI", sans-serif; }
.t { flex:0 0 330px; padding:0 22px 0 30px; color:#5eead4; font-size:17px; line-height:1.25; letter-spacing:.02em; border-right:1px solid #334155; }
.c { flex:1; padding:0 34px 0 26px; }
</style></head><body><div class="t">%s</div><div class="c">%s</div></body></html>"""


def cues(text: str) -> list[str]:
    """Sentences, with a long one split at a comma near its middle."""
    out = []
    for sentence in re.split(r"(?<=[.!?:])\s+", text.strip()):
        parts = [sentence]
        while any(len(p) > LIMIT for p in parts):
            longest = max(parts, key=len)
            commas = [m.end() for m in re.finditer(r", ", longest)]
            if not commas:
                break
            cut = min(commas, key=lambda i: abs(i - len(longest) / 2))
            at = parts.index(longest)
            parts[at : at + 1] = [longest[:cut].strip(), longest[cut:].strip()]
        out.extend(parts)
    merged = []
    for cue in out:  # a very short sentence joins the one before it
        if merged and len(cue) < 28 and len(merged[-1]) + len(cue) < LIMIT:
            merged[-1] += " " + cue
        else:
            merged.append(cue)
    return merged


async def main() -> None:
    folder = WORK / "captions"
    folder.mkdir(exist_ok=True)
    scenes = json.loads((HERE / "scenes.json").read_text(encoding="utf-8"))
    index = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page(viewport={"width": 1920, "height": 100})
        for scene in scenes:
            parts = cues(scene["text"])
            letters = sum(len(c) for c in parts)
            t, rows = 0.0, []
            for n, cue in enumerate(parts):
                share = DUR[scene["id"]] * len(cue) / letters
                name = f"{scene['id']}_{n:02d}.png"
                await page.set_content(PAGE % (html.escape(scene["title"]), html.escape(cue)))
                await page.screenshot(path=str(folder / name))
                rows.append([round(t, 2), round(t + share, 2), name, cue])
                t += share
            index[scene["id"]] = rows
        await browser.close()
    (WORK / "captions.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    print("cues:", sum(len(v) for v in index.values()))


asyncio.run(main())
