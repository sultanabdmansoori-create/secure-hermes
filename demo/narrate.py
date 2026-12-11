"""Narration clips for the demo video: one audio file per scene of scenes.json, and their lengths.

    python demo/narrate.py <work>            macOS `say` (offline; the default voice below)
    python demo/narrate.py <work> --lengths  only measure clips already in <work>/audio

Writes <work>/audio/<id>.mp3 and <work>/durations.txt ("<id> <seconds>" per line). Any
text-to-speech tool can replace the clips: put its files in <work>/audio and run with --lengths.
The spoken form differs from the caption only where a voice would misread a name (SPOKEN below).
"""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(sys.argv[1])
VOICE, RATE = "Daniel", "172"
# Written form -> spoken form, for names a voice reads badly.
SPOKEN = {
    "Core42": "Core forty-two",
    "UAE North": "U A E North",
    "llama.cpp": "llama C P P",
    "Open WebUI": "Open Web U I",
    "CSV": "C S V",
    "IBAN": "eye ban",
    "an ID ": "an I D ",
    "GPU": "G P U",
    "CI gate": "C I gate",
    "a typed 400 error": "a typed four hundred error",
    "never a 500": "never a five hundred",
    "get 429 with": "get four twenty-nine with",
    "752 of 752": "seven hundred and fifty-two of seven hundred and fifty-two",
    "attached and.": "attached, and.",
}


def spoken(text: str) -> str:
    for written, said in SPOKEN.items():
        text = text.replace(written, said)
    return text


def seconds(clip: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(clip)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return float(out.strip())


def main() -> None:
    audio = WORK / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    scenes = json.loads((HERE / "scenes.json").read_text(encoding="utf-8"))
    lines = []
    for scene in scenes:
        clip = audio / f"{scene['id']}.mp3"
        if "--lengths" not in sys.argv:
            aiff = audio / f"{scene['id']}.aiff"
            subprocess.run(["say", "-v", VOICE, "-r", RATE, "-o", str(aiff), spoken(scene["text"])], check=True)
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(aiff), "-ar", "48000", "-b:a", "160k", str(clip)], check=True
            )
            aiff.unlink()
        lines.append(f"{scene['id']} {seconds(clip):.2f}")
    (WORK / "durations.txt").write_text("\n".join(lines) + "\n")
    total = sum(float(line.split()[1]) for line in lines)
    print("\n".join(lines))
    print(f"narration: {total / 60:.1f} min in {len(lines)} clips")


main()
