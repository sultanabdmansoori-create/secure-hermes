"""Put together what the demo film shows: the schedule of its scenes and the data its pages draw.

    python demo/build_film.py <work> <repo>

Reads the narration timing (narrate.py), the live recordings (record.py), the captured terminal
runs (capture.py, in <work>/term) and the repository's own result files, and writes <work>/film/:
the film's page (a copy of demo/film/), data.js with everything the page needs, and captions.srt.

Nothing is typed in here that could be read from the system: the scene lengths come from the
narration, the browser frames and the status lines from the recording, the terminal lines from
the captured runs, the attack-battery counts from results/adversarial, the commit from git.
A live scene is shown at its real speed except where the recording waited for a model (and, where
the narration leaves no room, where it typed): those stretches are shortened, and the film says
so on screen with the factor.
"""

import itertools
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

WORK = Path(sys.argv[1]).resolve()
REPO = Path(sys.argv[2]).resolve()
HERE = Path(__file__).resolve().parent
OUT = WORK / "film"
LIVE = WORK / "live"
FPS = 30
LEAD, TAIL = 0.7, 0.6  # the same as in record.py
MAX_WAIT_SPEED = 20.0


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True).stdout.strip()


def captions(words: list[list]) -> list[list]:
    """Caption lines as [first word, last word + 1]: each sentence in even parts of about 55 letters."""
    lines, first = [], 0
    for last, (word, _, _) in enumerate(words):
        if word[-1] not in ".?!" and last != len(words) - 1:
            continue
        size = [len(w[0]) + 1 for w in words[first : last + 1]]
        target = sum(size) / max(1, round(sum(size) / 55))
        start, run = first, 0
        for i in range(first, last + 1):
            run += size[i - first]
            rest = sum(size[i - first + 1 :])
            clause = words[i][0][-1] in ",:;"
            if i == last or ((run >= target - 4 or (clause and run >= 0.7 * target)) and rest >= 0.5 * target):
                lines.append([start, i + 1])
                start, run = i + 1, 0
        first = last + 1
    return lines


def spans_of(marks: list[dict], end: float, waiting: str) -> list[tuple]:
    """The recording in stretches: (from, to, film time it starts at, speed, what it shows)."""
    waits = sorted(m["wait"] for m in marks if "wait" in m)
    syncs = [[0.0, 0.0]] + [m["sync"] for m in marks if "sync" in m]
    syncs.append([end, syncs[-1][1] + end - syncs[-1][0]])
    spans = []
    for (r0, f0), (r1, f1) in itertools.pairwise(syncs):
        pieces, t = [], r0
        for w0, w1 in ((max(w0, r0), min(w1, r1)) for w0, w1 in waits):
            if w1 <= w0:
                continue
            if w0 > t:
                pieces.append((t, w0, False))
            pieces.append((w0, w1, True))
            t = w1
        if t < r1:
            pieces.append((t, r1, False))
        shown = sum(b - a for a, b, is_wait in pieces if not is_wait)
        waited = sum(b - a for a, b, is_wait in pieces if is_wait)
        room = f1 - f0
        show_speed = wait_speed = 1.0
        if shown + waited > room + 1e-6:
            if waited and shown + waited / MAX_WAIT_SPEED <= room:
                wait_speed = waited / (room - shown)
            else:
                wait_speed = MAX_WAIT_SPEED if waited else 1.0
                show_speed = shown / max(room - waited / wait_speed, 0.05) if shown else 1.0
        film = f0
        for a, b, is_wait in pieces:
            speed = wait_speed if is_wait else show_speed
            spans.append((a, b, film, speed, waiting if is_wait else "typing"))
            film += (b - a) / speed
    return spans


def live_scene(sid: str) -> dict | None:
    """The time map of a recorded scene: when the film shows each frame, zooms and runs fast."""
    path = LIVE / sid / "timeline.json"
    if not path.exists():
        return None
    tl = json.loads(path.read_text())
    marks, end = tl["marks"], tl["end"]
    spans = spans_of(marks, end, "waiting for the page" if sid in PAGE_WAITS else "waiting for the model")

    def to_film(real: float) -> float:
        for a, b, film, speed, _ in spans:
            if real <= b:
                return film + (max(real, a) - a) / speed
        return spans[-1][2] + (spans[-1][1] - spans[-1][0]) / spans[-1][3]

    frames: list[list] = []
    for at, name in tl["frames"]:
        film = round(to_film(at), 3)
        if frames and film - frames[-1][0] < 1 / FPS:
            frames[-1][1] = name  # more frames than the film has: the latest one wins
        else:
            frames.append([film, name])
    wide = [W / 2, H / 2, 1.0]
    camera: list[list] = [[0.0, wide]]
    for m in (m for m in marks if "focus" in m):
        if m["focus"] is None:
            camera.append([round(to_film(m["t"]), 2), wide])
        else:
            x, y, w, h = m["rect"]
            if m["focus"] in WHOLE_LINES:
                x, w = COLUMN
            dx, dy, dw, dh = TRIM.get((sid, m["focus"]), (0, 0, 0, 0))
            x, y, w, h = x + dx, y + dy, w + dw, h + dh
            zoom = max(1.0, min(1.6, 0.94 * min(W / w, H / h)))
            camera.append([round(to_film(m["t"]), 2), [x + w / 2, y + h / 2, round(zoom, 3)], [x, y, w, h]])
    fast = [
        [round(film, 2), round(film + (b - a) / speed, 2), round(speed, 1), kind, round(b - a, 1)]
        for a, b, film, speed, kind in spans
        if speed > 1.15 and (b - a) / speed > 0.25
    ]
    cut = next((m for m in marks if "cut" in m), None)
    return {
        "dir": f"../live/{sid}/",
        "frames": frames,
        "camera": camera,
        "fast": fast,
        "cut": round(to_film(cut["t"]), 2) if cut else None,
        "end": round(to_film(end), 2),
    }


W, H = 1280, 720
COLUMN = (135, 1066)  # where Open WebUI lays out a chat's text on a page this wide
WHOLE_LINES = {"approve", "files"}  # zooms that would otherwise cut the answer's lines short
PAGE_WAITS = {"s08_review", "s13_operations"}  # scenes whose waits are page loads, not model calls
TRIM = {("s09_hostile_file", "refused"): (0, 34, 0, -50)}  # so the ring does not run through a line of text


def terminal(name: str) -> list[dict]:
    path = WORK / "term" / f"{name}.json"
    if not path.exists():
        return []
    capture = json.loads(path.read_text())
    home = str(Path.home())
    runs = []
    for run in capture["runs"]:
        lines = [line.replace(str(REPO), "<repo>").replace(home, "~") for _, line in run["lines"]]
        runs.append({"cmd": run["cmd"], "secs": run["secs"], "exit": run["exit"], "lines": lines})
    return [{"captured": capture["captured"], "runs": runs}]


def main() -> None:
    scenes = json.loads((HERE / "scenes.json").read_text(encoding="utf-8"))
    narration = json.loads((WORK / "narration.json").read_text(encoding="utf-8"))
    state_file = LIVE / "state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(HERE / "film", OUT)
    clock, out_scenes, srt, report = 0.0, [], [], []

    def stamp(t: float) -> str:
        ms = round(t * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    for scene in scenes:
        sid = scene["id"]
        words = narration[sid]["words"]
        length = LEAD + narration[sid]["seconds"] + TAIL
        live = live_scene(sid)
        if live and live["cut"] is None:
            length = max(length, live["end"])
        length = round(length * FPS + 0.499) / FPS
        lines = captions(words)
        for a, b in lines:
            t0 = clock + LEAD + words[a][1]
            t1 = clock + LEAD + (words[b][1] if b < len(words) else words[-1][2] + 0.35)
            srt.append(f"{len(srt) + 1}\n{stamp(t0)} --> {stamp(t1)}\n{' '.join(w[0] for w in words[a:b])}\n")
        out_scenes.append({
            "id": sid,
            "title": scene["title"],
            "start": round(clock, 4),
            "dur": round(length, 4),
            "words": words,
            "lines": lines,
            "live": live,
            "status": state.get("status_" + sid, ""),
        })  # fmt: skip
        fast = ", ".join(
            f"x{f[2]:g} for {f[1] - f[0]:.1f} s ({f[3]}, {f[4]:.0f} s real)" for f in (live or {}).get("fast", [])
        )
        report.append(f"{int(clock // 60)}:{int(clock % 60):02d}  {sid:18s} {length:5.1f} s  {fast}")
        clock += length

    adversarial = json.loads(sorted((REPO / "results/adversarial").glob("*.json"))[-1].read_text())
    made = LIVE / "made" / "made.json"
    probe = LIVE / "probe.json"
    if (LIVE / "made" / "brief.png").exists():
        shutil.copy(LIVE / "made" / "brief.png", OUT / "brief.png")
    recovery = terminal("term_recovery")
    release = ""
    for run in recovery[0]["runs"] if recovery else []:
        for line in run["lines"]:
            if match := re.match(r"\* (\w{12}) .*commit (\w{7})", line):
                release, built_from = match.group(1), match.group(2)
    film = {
        "fps": FPS,
        "lead": LEAD,
        "total": round(clock, 4),
        "commit": git("rev-parse", "--short", "HEAD"),
        "commits": int(git("rev-list", "--count", "HEAD")),
        "release": release,
        "builtFrom": built_from if release else "",
        "recorded": subprocess.run(["date", "+%-d %B %Y"], capture_output=True, text=True).stdout.strip(),
        "scenes": out_scenes,
        "adversarial": {
            "run": adversarial["run"],
            "passed": adversarial["passed"],
            "cases": adversarial["cases"] if isinstance(adversarial["cases"], int) else len(adversarial["results"]),
            "minutes": adversarial.get("minutes"),
            "by": adversarial["by_category"],
            "outage": [
                {
                    "name": r.get("name") or r.get("case") or r.get("id"),
                    "detail": str(r.get("detail") or r.get("got") or ""),
                }
                for r in adversarial["results"]
                if r.get("category") == "outage"
            ],
        },
        "made": json.loads(made.read_text(encoding="utf-8")) if made.exists() else {"sheet": []},
        "probe": json.loads(probe.read_text(encoding="utf-8")) if probe.exists() else [],
        "term": {name: terminal("term_" + name) for name in ("failures", "recovery", "check", "ci")},
    }
    (OUT / "data.js").write_text("window.FILM = " + json.dumps(film, ensure_ascii=False) + ";\n", encoding="utf-8")
    (WORK / "captions.srt").write_text("\n".join(srt), encoding="utf-8")
    (WORK / "schedule.json").write_text(
        json.dumps([{"id": s["id"], "title": s["title"], "start": s["start"], "dur": s["dur"]} for s in out_scenes])
    )
    print("\n".join(report))
    print(f"film: {clock / 60:.2f} min, {round(clock * FPS)} frames")


if __name__ == "__main__":
    main()
