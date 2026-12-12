"""Find the page each heading starts on (as numbered in the footer) and report the layout."""

import json
import subprocess
import sys
from pathlib import Path

pdf, out = sys.argv[1], sys.argv[2]
titles = json.loads((Path(out).parent / "titles.json").read_text())
text = subprocess.run(["pdftotext", "-layout", pdf, "-"], capture_output=True, text=True, check=True).stdout
pages = text.split("\f")[:-1]
heads = {}
for i, page in enumerate(pages):
    if i == 0:
        continue  # the cover, with the contents list
    for line in page.split("\n"):
        s = " ".join(line.split())
        if s in titles:
            heads.setdefault(s, i)
Path(out).write_text(json.dumps(heads, ensure_ascii=False, indent=1), encoding="utf-8")
a = heads.get(titles[9])
print(
    f"{len(pages)} pages; cover 1; main body {heads.get(titles[0])} to {a - 1 if a else '?'}; appendices {a} to {len(pages) - 1}"
)
print("  " + "  ".join(f"{v}:{k.split('.')[0]}" for k, v in heads.items()))
missing = [t for t in titles if t not in heads]
if missing:
    print("  NOT FOUND:", missing)
