"""Run commands and keep each output line with its time, for the demo's terminal replays.

python demo/capture.py term_check.json "make check" ["second command" ...]
"""

import json
import os
import subprocess
import sys
import time

out, commands = sys.argv[1], sys.argv[2:]
env = {**os.environ, "PYTHONUNBUFFERED": "1", "TERM": "dumb", "NO_COLOR": "1"}
runs = []
for cmd in commands:
    t0 = time.monotonic()
    p = subprocess.Popen(
        cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, bufsize=1
    )
    lines = [[round(time.monotonic() - t0, 2), line.rstrip("\n")] for line in p.stdout]
    p.wait()
    runs.append({"cmd": cmd, "exit": p.returncode, "lines": lines, "secs": round(time.monotonic() - t0, 1)})
    print(cmd, "exit", p.returncode, "lines", len(lines))
with open(out, "w") as f:
    json.dump({"captured": time.strftime("%d %B %Y").lstrip("0"), "runs": runs}, f)
