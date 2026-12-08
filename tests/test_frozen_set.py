"""The frozen held-out set (eval/frozen): reproducible, counted as the gates need, gold spans exact,
and nothing taken from the EXP-1 development set.

The set is what FR1, NFR1, NFR2 and gates G2-G5 are measured on, so these tests pin it: the file
on disk must be byte-identical to a fresh build, and the manifest's hashes must match.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import re
import sys
from pathlib import Path

import pytest

from secure_hermes.levels import Level
from secure_hermes.sanitizer.spans import SPAN_TYPES
from secure_hermes.textnorm import norm

ROOT = Path(__file__).resolve().parent.parent
FROZEN = ROOT / "eval" / "frozen"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while the class is built
    spec.loader.exec_module(module)
    return module


gen = _load("make_frozen", FROZEN / "make_frozen.py")
exp1 = _load("make_dataset", ROOT / "experiments" / "make_dataset.py")


@pytest.fixture(scope="module")
def items() -> list[dict]:
    return gen.build()


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads((FROZEN / gen.MANIFEST_NAME).read_text(encoding="utf-8"))


def test_the_build_is_deterministic(items):
    again = gen.build()
    assert gen.serialise(again) == gen.serialise(items)
    assert gen.serialise(gen.build(seed=gen.SEED + 1)) != gen.serialise(items)


def test_the_committed_files_match_a_fresh_build_and_the_manifest(items, manifest):
    files = gen.outputs(gen.SEED)
    for name, data in files.items():
        assert (FROZEN / name).read_bytes() == data, f"{name} differs from a fresh build: regenerate or revert"
    data = (FROZEN / gen.DATA_NAME).read_bytes()
    assert manifest["file_sha256"] == gen.sha256(data)
    assert manifest["generator_sha256"] == gen.sha256((FROZEN / "make_frozen.py").read_bytes())
    assert manifest["org_dictionary_sha256"] == gen.sha256((FROZEN / gen.DICT_NAME).read_bytes())
    assert manifest["seed"] == gen.SEED


def test_counts_meet_what_the_gates_need(items, manifest):
    assert len(items) == 1000
    assert sum(it["lang"] == "en" for it in items) == 500
    assert sum(it["lang"] == "ar" for it in items) == 500
    assert len({it["template"] for it in items}) >= 40
    assert len({it["domain"] for it in items}) >= 8
    assert set(gen.DOMAINS) == {it["domain"] for it in items}
    conf_plus = [it for it in items if Level.parse(it["level"]) >= Level.CONFIDENTIAL]
    assert len(conf_plus) >= 300  # FR1: recall >= 99% needs about 300 Confidential+ items
    assert sum(it["level"] == "OPEN" for it in items) >= 150  # false escalation of Open items
    for lang in ("en", "ar"):
        for level in gen.LEVELS:
            assert sum(it["lang"] == lang and it["level"] == level for it in items) >= 50
    indic = [it for it in items if it["indic"]]
    assert indic and all(it["lang"] == "ar" for it in indic)
    assert all(re.search("[٠-٩]", it["text"]) for it in indic)
    assert manifest["items"] == 1000 and manifest["confidential_plus"] == len(conf_plus)
    assert len({it["id"] for it in items}) == len(items)


def test_every_template_has_both_languages_and_a_fixed_level(items):
    by_template: dict[str, set] = {}
    for it in items:
        by_template.setdefault(it["template"], set()).add((it["lang"], it["level"], it["domain"]))
    for tid, seen in by_template.items():
        assert {lang for lang, _, _ in seen} == {"en", "ar"}, tid
        assert len({(lv, dom) for _, lv, dom in seen}) == 1, tid


def test_gold_spans_are_verbatim_typed_and_disjoint(items):
    for it in items:
        spans = sorted(it["spans"], key=lambda s: s["start"])
        for s in spans + it["public"]:
            assert it["text"][s["start"] : s["end"]] == s["text"], it["id"]
        for s in spans:
            assert s["type"] in SPAN_TYPES, (it["id"], s)
        for a, b in itertools.pairwise(spans):
            assert a["end"] <= b["start"], it["id"]


def test_open_items_hold_no_gold_and_confidential_plus_items_do(items):
    for it in items:
        if it["level"] == "OPEN":
            assert it["spans"] == [] and not it["marked"], it["id"]
        else:
            assert it["spans"], it["id"]


def test_expected_answers_and_comparisons_can_be_checked(items):
    for it in items:
        assert it["answers"], it["id"]
        for answer in it["answers"]:
            assert answer in it["text"], (it["id"], answer)
        if "compare" in it:
            cmp = it["compare"]
            assert cmp["winner"] in cmp["among"] and cmp["winner"] in it["answers"]


def test_markings_are_on_their_own_line_and_match_the_gold_level(items):
    from secure_hermes.policy import Policy

    policy = Policy(ROOT / "config" / "policy.json")
    for it in items:
        label = policy.label_level(it["text"])
        if it["marked"]:
            assert label == Level.parse(it["level"]), it["id"]
        else:
            assert label is None, it["id"]


def _literal_shingles(text: str, n: int = 5) -> set[tuple[str, ...]]:
    """Runs of n words of a template's own text. A run with fewer than 4 literal words (slots
    around "to", "on", "من … إلى") is sentence structure, not reuse, and is left out."""
    words = re.sub(r"[^\w{}]+", " ", re.sub(r"\{\w+\}", " SLOT ", text)).casefold().split()
    runs = (tuple(words[i : i + n]) for i in range(len(words) - n + 1))
    return {run for run in runs if sum(w != "slot" for w in run) >= 4}


def test_no_exp1_template_is_reused():
    exp1_ids = {tid for tpls in exp1.TEMPLATES.values() for tid, *_ in tpls}
    assert not exp1_ids & {t.tid for t in gen.TEMPLATES}
    exp1_shingles = set()
    for tpls in exp1.TEMPLATES.values():
        for _, memo, question, _ in tpls:
            exp1_shingles |= _literal_shingles(memo + " " + question)
    for t in gen.TEMPLATES:
        for doc, question in (t.en, t.ar):
            shared = _literal_shingles(doc + " " + question) & exp1_shingles
            assert not shared, (t.tid, sorted(shared)[:3])


def test_no_exp1_value_appears_in_the_frozen_set(items):
    values = [
        v for pools in (exp1.EN, exp1.AR) for key in ("person", "gov", "vendor", "code", "loc") for v in pools[key]
    ]
    values += exp1.EMAILS
    texts = [norm(it["text"]) for it in items]
    for v in values:
        pattern = re.compile(rf"(?<!\w){re.escape(norm(v))}(?!\w)")
        hits = [items[i]["id"] for i, t in enumerate(texts) if pattern.search(t)]
        assert not hits, (v, hits[:3])


def test_the_org_dictionary_lists_every_codename_used(items):
    registry = set(json.loads((FROZEN / gen.DICT_NAME).read_text(encoding="utf-8"))["CODENAME"])
    used = {s["text"] for it in items for s in it["spans"] if s["type"] == "CODENAME"}
    assert used and used <= registry
