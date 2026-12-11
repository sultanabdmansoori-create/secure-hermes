"""The measured results in results/ are committed, so they must hold no key and no local path.

Found by review: the files-in/out runner saved its arguments, gateway key included, in every result
file. This test reads every committed-to-be result file, logs included, and fails on a key-shaped value, a
field named like a key, or a path under a home directory.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

RESULTS = Path(__file__).resolve().parent.parent / "results"
SUFFIXES = {".json", ".jsonl", ".md", ".csv", ".txt", ".log"}
FILES = sorted(p for p in RESULTS.rglob("*") if p.is_file() and p.suffix in SUFFIXES)

# the shapes scripts/init_env.py generates (sh-..., svc-...), plus provider-style bearer keys
KEY_VALUE = re.compile(r"(?<![\w-])(?:sh|svc)-[A-Za-z0-9_-]{20,}|\bBearer\s+[A-Za-z0-9._-]{20,}")
KEY_FIELD = re.compile(r'"[a-z_]*(?:key|secret|token|password)[a-z_]*"\s*:\s*"[^"]{12,}"', re.I)
HOME_PATH = re.compile(r"/Users/[^/\s\"]+|/home/[^/\s\"]+|[A-Z]:\\\\Users\\\\")


@pytest.mark.skipif(not FILES, reason="no result files")
@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(RESULTS)))
def test_a_result_file_holds_no_key_and_no_local_path(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    assert not KEY_VALUE.search(text), "a key-shaped value"
    assert not KEY_FIELD.search(text), "a field named like a key, with a value"
    assert not HOME_PATH.search(text), "a path under a home directory"


def test_the_runner_drops_the_gateway_key_from_what_it_saves():
    src = (Path(__file__).resolve().parent.parent / "scripts" / "e2e_artifacts.py").read_text(encoding="utf-8")
    assert '"args": vars(args)' not in src and 'k != "gateway_key"' in src
