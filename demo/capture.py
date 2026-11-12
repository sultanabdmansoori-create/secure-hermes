"""Run a command and keep its output with the time of each line, for the demo's terminal replays.

python demo/capture.py "make check" term_check.json
"""

import json
import os
import subprocess
import sys
import time

cmd, out = sys.argv[1], sys.argv[2]
env = {**os.environ, "PYTHONUNBUFFERED": "1", "TERM": "dumb", "NO_COLOR": "1"}
t0 = time.monotonic()
p = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, bufsize=1)
lines = [[round(time.monotonic() - t0, 2), line.rstrip("\n")] for line in p.stdout]
p.wait()
with open(out, "w") as f:
    json.dump({"cmd": cmd, "exit": p.returncode, "lines": lines, "secs": round(time.monotonic() - t0, 1)}, f)
print(cmd, "exit", p.returncode, "lines", len(lines))
