"""Narration for the demo film: the spoken text of each scene, and when each word is said.

    python demo/narrate.py <work> --spoken   print the text to give a text-to-speech service
    python demo/narrate.py <work> --say      make the clips with the macOS voice (nothing leaves this machine)
    python demo/narrate.py <work>            time the clips in <work>/audio/<id>.mp3 against scenes.json

The submitted film uses an ElevenLabs voice: the spoken text was sent to ElevenLabs and its clips
were saved as <work>/audio/<id>.mp3. The last form then writes <work>/narration.json with the
length of every clip and the start and end of every written word, found by transcribing the clip
on this machine (faster-whisper, the model the gateway already uses for audio attachments) and
matching the transcript to the text. The film takes its scene lengths, its captions and the
moments its animations start from that file.

The spoken form differs from the written one only where a voice would misread a name (SPOKEN).
"""

import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(sys.argv[1])
SAY_VOICE, SAY_RATE = "Daniel", "172"
# Written form -> spoken form, for names a voice reads badly.
SPOKEN = {
    "Open WebUI": "Open Web U I",
    "Core42": "Core forty-two",
    "llama.cpp": "llama C P P",
    "Qwen": "Kwen",
    "mypy": "my-pie",
    "gitleaks": "git-leaks",
    "UAE North": "U A E North",
    "429": "four twenty-nine",
    "400 error": "four hundred error",
    "never a 500": "never a five hundred",
    "IBAN": "eye-ban",
    "CSV": "C S V",
    "make up": "make-up",
    "Make check": "Make-check",
    "3,613": "three thousand six hundred and thirteen",
    "752 of 752": "seven hundred and fifty-two of seven hundred and fifty-two",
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


def samples(clip: Path):
    """The clip as 16 kHz mono floats, decoded by ffmpeg."""
    import numpy

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(clip), "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return numpy.frombuffer(raw, dtype=numpy.float32)


def key(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def word_times(written: list[str], heard: list[tuple[str, float, float]], length: float) -> list[list]:
    """Start and end of each written word: taken from the matching heard word, spread evenly between matches."""
    times: list[tuple[float, float] | None] = [None] * len(written)
    match = difflib.SequenceMatcher(None, [key(w) for w in written], [key(h[0]) for h in heard], autojunk=False)
    for block in match.get_matching_blocks():
        for k in range(block.size):
            times[block.a + k] = (heard[block.b + k][1], heard[block.b + k][2])
    i = 0
    while i < len(written):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(written) and times[j] is None:
            j += 1
        before, after = times[i - 1] if i else None, times[j] if j < len(written) else None
        start = before[1] if before else 0.0
        end = after[0] if after else length
        weights = [len(w) + 1 for w in written[i:j]]
        at = start
        for k, weight in enumerate(weights):
            step = (end - start) * weight / sum(weights)
            times[i + k] = (at, at + step)
            at += step
        i = j
    return [[w, round(t[0], 2), round(t[1], 2)] for w, t in zip(written, times, strict=True) if t]


def main() -> None:
    audio = WORK / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    scenes = json.loads((HERE / "scenes.json").read_text(encoding="utf-8"))
    if "--spoken" in sys.argv:
        for scene in scenes:
            print(f"## {scene['id']}\n{spoken(scene['text'])}\n")
        return
    if "--say" in sys.argv:
        for scene in scenes:
            aiff = audio / f"{scene['id']}.aiff"
            subprocess.run(["say", "-v", SAY_VOICE, "-r", SAY_RATE, "-o", str(aiff), spoken(scene["text"])], check=True)
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(aiff), "-ar", "48000", "-b:a", "160k",
                 str(audio / f"{scene['id']}.mp3")],
                check=True,
            )  # fmt: skip
            aiff.unlink()
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from faster_whisper import WhisperModel

    model = WhisperModel("small", device="cpu", compute_type="int8")
    narration = {}
    for scene in scenes:
        clip = audio / f"{scene['id']}.mp3"
        length = seconds(clip)
        segments, _ = model.transcribe(samples(clip), language="en", beam_size=5, word_timestamps=True)
        heard = [(w.word.strip(), w.start, w.end) for s in segments for w in s.words]
        written = scene["text"].split()
        said = spoken(scene["text"]).split()
        # Match the transcript to the spoken form, then give each written word the span of its spoken words.
        timed = word_times(said, heard, length)
        if len(said) != len(written):
            spans = difflib.SequenceMatcher(None, written, said, autojunk=False).get_opcodes()
            merged = []
            for tag, a0, a1, b0, b1 in spans:
                if tag == "equal":
                    merged += timed[b0:b1]
                elif a1 > a0 and b1 > b0:
                    t0, t1 = timed[b0][1], timed[b1 - 1][2]
                    for k in range(a1 - a0):
                        merged.append([
                            written[a0 + k],
                            round(t0 + (t1 - t0) * k / (a1 - a0), 2),
                            round(t0 + (t1 - t0) * (k + 1) / (a1 - a0), 2),
                        ])  # fmt: skip
            timed = merged
        narration[scene["id"]] = {"seconds": round(length, 2), "words": timed}
        print(f"{scene['id']:18s} {length:6.1f} s  {len(timed):3d} words, {len(heard)} heard")
    (WORK / "narration.json").write_text(json.dumps(narration, ensure_ascii=False), encoding="utf-8")
    total = sum(n["seconds"] for n in narration.values())
    print(f"narration: {total / 60:.1f} min in {len(narration)} clips")


if __name__ == "__main__":
    main()
