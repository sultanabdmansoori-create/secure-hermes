"""Render the demo film: one picture per frame of <work>/film/film.html, then the sound.

    python demo/render.py <work> --stills 120,45.5,s12+20     pictures to look at, in <work>/stills
    python demo/render.py <work> [--workers 6] [--out name]   the film: <work>/<name>.mp4 and .srt
    python demo/render.py <work> --sound-only                 the sound again, on the picture already rendered

The page is not played: for each frame the script calls the page's seek(frame), which puts every
animation, the recorded browser, the terminals and the captions at that moment, and takes a
picture. The film is therefore the same on any machine, however slow. Several browsers render
parts of the film side by side; ffmpeg joins them, lays each narration clip at its scene's start
(plus the lead-in the recorder used), puts the music under it, lowered while the voice speaks,
and brings the whole to a common loudness.
"""

import argparse
import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path

from playwright.async_api import async_playwright

FPS = 30
LEAD = 0.7  # the same as in record.py and build_film.py
SIZE = {"width": 1920, "height": 1080}


async def open_film(p, work: Path):
    browser = await p.chromium.launch(channel="chrome", args=["--hide-scrollbars", "--force-color-profile=srgb"])
    page = await browser.new_page(viewport=SIZE, device_scale_factor=1)
    await page.goto((work / "film" / "film.html").as_uri() + "?render")
    await page.evaluate("window.filmReady")
    return browser, page


async def stills(work: Path, spec: str, plain: bool) -> None:
    """Pictures of single moments: seconds of film, or scene+seconds such as s12+20."""
    schedule = json.loads((work / "schedule.json").read_text())
    out = work / "stills"
    out.mkdir(exist_ok=True)
    async with async_playwright() as p:
        browser, page = await open_film(p, work)
        if plain:  # a figure for a document: no caption and no progress line
            await page.add_style_tag(content="#caption, #progress { visibility: hidden }")
        for item in spec.split(","):
            if "+" in item:
                scene, offset = item.split("+")
                at = next(s["start"] for s in schedule if s["id"].startswith(scene)) + float(offset)
            else:
                at = float(item)
            await page.evaluate("f => seek(f)", round(at * FPS))
            await page.screenshot(path=str(out / f"{item.replace('+', '_')}.png"))
        problems = await page.evaluate("window.FILM_ERRORS")
        await browser.close()
    print("\n".join(problems) or f"{len(spec.split(','))} stills in {out}")


async def part(work: Path, index: int, first: int, last: int) -> None:
    """Frames first..last-1 into <work>/parts/NNN.mp4."""
    target = work / "parts" / f"{index:03d}.mp4"
    encoder = await asyncio.create_subprocess_exec(
        *["ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-",
         "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", "-color_range", "tv",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709", "-r", str(FPS), str(target)],
        stdin=subprocess.PIPE,
    )  # fmt: skip
    async with async_playwright() as p:
        browser, page = await open_film(p, work)
        cdp = await page.context.new_cdp_session(page)
        for frame in range(first, last):
            await page.evaluate("f => seek(f)", frame)
            shot = await cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 96})
            encoder.stdin.write(base64.b64decode(shot["data"]))
            await encoder.stdin.drain()
        problems = await page.evaluate("window.FILM_ERRORS")
        await browser.close()
    encoder.stdin.close()
    if await encoder.wait() or problems:
        sys.exit(f"part {index}: " + "; ".join(problems or ["ffmpeg failed"]))


def sound(work: Path, schedule: list[dict], total: float, picture: Path, out: Path) -> None:
    """The narration clips at their scenes, the music under them, the result joined to the picture."""
    inputs, chain, names = [], [], []
    for i, scene in enumerate(schedule):
        inputs += ["-i", str(work / "audio" / f"{scene['id']}.mp3")]
        ms = round((scene["start"] + LEAD) * 1000)
        chain.append(
            f"[{i + 1}:a]aresample=48000,aformat=channel_layouts=stereo,adelay={ms}:all=1[v{i}]"
        )  # input 0 is the picture
        names.append(f"[v{i}]")
    n = len(schedule)
    chain.append(f"{''.join(names)}amix=inputs={n}:normalize=0:dropout_transition=0,apad=whole_dur={total}[voice]")
    chain.append("[voice]asplit=2[say][key]")
    music = work / "music.mp3"
    if music.exists():
        inputs += ["-stream_loop", "-1", "-i", str(music)]
        chain.append(
            f"[{n + 1}:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.16,atrim=0:{total},"
            f"afade=t=in:d=1.5,afade=t=out:st={total - 3.5}:d=3.5[bed]"
        )
        chain.append("[bed][key]sidechaincompress=threshold=0.02:ratio=6:attack=120:release=900[low]")
        chain.append("[say][low]amix=inputs=2:normalize=0[mix]")
    else:
        chain.append("[say][key]amix=inputs=2:normalize=0,volume=0.5[mix]")
    chain.append(f"[mix]loudnorm=I=-16:TP=-1.5:LRA=11,atrim=0:{total}[out]")
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-i", str(picture), *inputs, "-filter_complex", ";".join(chain),
         "-map", "0:v", "-map", "[out]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
         "-movflags", "+faststart", "-metadata", "title=Secure Hermes: final implementation demo", str(out)],
        check=True,
    )  # fmt: skip


def film(work: Path, workers: int, name: str, picture_done: bool) -> None:
    schedule = json.loads((work / "schedule.json").read_text())
    total = schedule[-1]["start"] + schedule[-1]["dur"]
    frames = round(total * FPS)
    picture = work / "picture.mp4"
    if not picture_done:
        frames_to_picture(work, workers, frames, picture)
    out = work / f"{name}.mp4"
    sound(work, schedule, total, picture, out)
    (work / f"{name}.srt").write_text((work / "captions.srt").read_text(encoding="utf-8"), encoding="utf-8")
    print(f"{out}: {frames} frames, {total / 60:.2f} min")


def frames_to_picture(work: Path, workers: int, frames: int, picture: Path) -> None:
    parts = work / "parts"
    parts.mkdir(exist_ok=True)
    for old in parts.glob("*.mp4"):
        old.unlink()
    step = -(-frames // workers)
    running = [
        subprocess.Popen([sys.executable, __file__, str(work), "--part", f"{i},{a},{min(frames, a + step)}"])
        for i, a in enumerate(range(0, frames, step))
    ]
    if any(r.wait() for r in running):
        sys.exit("a part failed")
    listing = work / "parts" / "list.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in sorted(parts.glob("*.mp4"))))
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(picture)],
        check=True,
    )  # fmt: skip


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("--stills")
    ap.add_argument("--plain", action="store_true", help="stills without the caption and the progress line")
    ap.add_argument("--part")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", default="Secure_Hermes_Final_Demo")
    ap.add_argument("--sound-only", action="store_true", help="keep <work>/picture.mp4 and only lay the sound again")
    args = ap.parse_args()
    work = args.work.resolve()
    if args.stills:
        asyncio.run(stills(work, args.stills, args.plain))
    elif args.part:
        index, first, last = (int(v) for v in args.part.split(","))
        asyncio.run(part(work, index, first, last))
    else:
        film(work, args.workers, args.out, args.sound_only)
