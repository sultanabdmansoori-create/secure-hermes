"""Cut the recording into scenes, fit each to its narration, add the caption strip, and join them
into one H.264/AAC MP4.

    python demo/assemble.py <work> <out.mp4>

Only the time spent waiting for a model is fast-forwarded (at most 12x); when the screen is shorter
than the narration the last frame is held. The recording is 1920 x 980; the caption strip below
makes 1920 x 1080. Also writes <out>.srt, the same captions as a subtitle file.
"""

import json
import subprocess
import sys
from pathlib import Path

WORK = Path(sys.argv[1])
OUT = Path(sys.argv[2])
tl = json.loads((WORK / "timeline.json").read_text())
video = tl["video"]
marks = tl["marks"]
DUR = {line.split()[0]: float(line.split()[1]) for line in (WORK / "durations.txt").read_text().splitlines()}
CUES = json.loads((WORK / "captions.json").read_text(encoding="utf-8"))
LEAD, TAIL = 0.35, 0.55
segdir = WORK / "segments"
segdir.mkdir(exist_ok=True)
report, parts, srt, clock = [], [], [], 0.0
starts: list[str] = []  # "m:ss scene-id", for the contents list in docs/DEMO_SCRIPT.md
scenes = [m for m in marks if "scene" in m]
waits = [m["wait"] for m in marks if "wait" in m]


def stamp(t: float) -> str:
    ms = round(t * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


for i, m in enumerate(scenes[:-1]):
    sid, a, b = m["scene"], m["start"], scenes[i + 1]["start"]
    # Pieces of the scene: waiting for a model (fast-forwarded) and everything else (real time).
    pieces, t = [], a
    for w0, w1 in sorted((max(a, w0), min(b, w1)) for w0, w1 in waits if w1 > a and w0 < b):
        if w0 > t:
            pieces.append((t, w0, False))
        pieces.append((w0, w1, True))
        t = w1
    if t < b:
        pieces.append((t, b, False))
    show = sum(e - s0 for s0, e, w in pieces if not w)
    wait = sum(e - s0 for s0, e, w in pieces if w)
    need = LEAD + DUR[sid] + TAIL
    wspeed = 1.0 if show + wait <= need or wait == 0 else min(12.0, max(1.0, wait / max(need - show, 0.12 * wait)))
    sspeed = min(1.6, (show + wait / wspeed) / need) if (wait == 0 and show > need) else 1.0
    shown = show / sspeed + wait / wspeed
    freeze = max(0.0, need - shown)
    total = max(shown + freeze, need)
    chains = []
    for k, (s0, e, w) in enumerate(pieces):
        sp = wspeed if w else sspeed
        chains.append(f"[0:v]trim=start={s0 - a:.3f}:end={e - a:.3f},setpts=(PTS-STARTPTS)/{sp:.4f}[p{k}]")
    concat = "".join(f"[p{k}]" for k in range(len(pieces))) + f"concat=n={len(pieces)}:v=1:a=0[c]"
    # The caption strip: 100 pixels under the recording, one image a cue while it is spoken.
    cues = CUES[sid]
    strip = [f"[c]fps=30,tpad=stop_mode=clone:stop_duration={freeze + 1:.3f},pad=1920:1080:0:0:color=0x0f172a[b0]"]
    inputs = []
    for n, (c0, c1, name, text) in enumerate(cues):
        inputs += ["-i", str(WORK / "captions" / name)]
        end = total if n == len(cues) - 1 else LEAD + c1
        strip.append(
            f"[b{n}][{n + 2}:v]overlay=0:980:enable='between(t,{0 if n == 0 else LEAD + c0:.2f},{end:.2f})'[b{n + 1}]"
        )
        srt.append(f"{len(srt) + 1}\n{stamp(clock + LEAD + c0)} --> {stamp(clock + LEAD + c1)}\n{text}\n")
    vf = f"[b{len(cues)}]format=yuv420p[v]"
    af = f"[1:a]aresample=48000,adelay={int(LEAD * 1000)}|{int(LEAD * 1000)},apad[a]"
    out = segdir / f"{i:02d}_{sid}.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", video,
            "-i", str(WORK / "audio" / f"{sid}.mp3"),
            *inputs,
            "-filter_complex", ";".join([*chains, concat, *strip, vf, af]),
            "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-r", "30",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
            str(out),
        ],
        check=True,
    )  # fmt: skip
    parts.append(out)
    starts.append(f"{int(clock // 60)}:{int(clock % 60):02d} {sid}")
    clock += total
    report.append(
        f"{sid:18s} screen {b - a:6.1f}s (wait {wait:5.1f}s x{wspeed:4.1f})  narration {DUR[sid]:5.1f}s  -> {total:5.1f}s"
    )

lst = segdir / "list.txt"
lst.write_text("".join(f"file '{p}'\n" for p in parts))
joined = WORK / "joined.mp4"
subprocess.run(
    ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)], check=True
)
# Loudness to -16 LUFS for speech; video stream copied.
subprocess.run(
    [
        "ffmpeg", "-v", "error", "-y", "-i", str(joined),
        "-c:v", "copy", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart",
        "-metadata", "title=Secure Hermes: demo of the final implementation and deployment",
        "-metadata", "comment=Recorded automatically with Playwright on the running system; narration is a synthesized voice; synthetic data only",
        str(OUT),
    ],
    check=True,
)  # fmt: skip
OUT.with_suffix(".srt").write_text("\n".join(srt), encoding="utf-8")
(WORK / "scene_starts.txt").write_text("\n".join(starts) + "\n")
print("\n".join(report))
dur = subprocess.run(
    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(OUT)],
    capture_output=True,
    text=True,
).stdout.strip()
print(f"wrote {OUT} ({float(dur) / 60:.1f} min)")
