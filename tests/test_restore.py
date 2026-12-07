"""Restoration: exactness, withholding, calculations and streaming equivalence (G4)."""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from secure_hermes.restore import (
    WITHHELD,
    RestoreStats,
    StreamRestorer,
    restore_text,
    restore_tool_arguments,
    safe_eval,
)
from secure_hermes.vault import SessionVault


def _vault() -> SessionVault:
    v = SessionVault.new("s_test")
    v.token_for("PERSON", "Aisha Al Suwaidi")  # [PERSON_1]
    v.token_for("AMOUNT", "AED 58,405,000")  # [AMOUNT_1]
    v.token_for("AMOUNT", "AED 12,000,000")  # [AMOUNT_2]
    v.token_for("ORG", 'Quote "Co" \\ LLC')  # [ORG_1], value with JSON-hostile characters
    return v


def test_exact_and_repaired_tokens_restore():
    v, stats = _vault(), RestoreStats()
    out = restore_text("[PERSON_1] approved [AMOUNT_1]; also [PERSON 1] and PERSON_1.", v, stats)
    assert out == "Aisha Al Suwaidi approved AED 58,405,000; also Aisha Al Suwaidi and Aisha Al Suwaidi."
    # "[PERSON 1]" and bare "PERSON_1" are repaired shapes; the other two are exact.
    assert stats.exact == 2 and stats.repaired == 2 and stats.withheld == 0


def test_unknown_token_is_withheld_never_guessed():
    v, stats = _vault(), RestoreStats()
    assert restore_text("Paid by [PERSON_7].", v, stats) == f"Paid by {WITHHELD}."
    assert stats.withheld == 1


def test_foreign_session_token_is_withheld():
    other = SessionVault.new("s_other")
    other.token_for("PERSON", "Someone Else")
    v = SessionVault.new("s_mine")
    assert restore_text("[PERSON_1]", v) == WITHHELD


def test_echoed_rank_tag_is_removed():
    v = _vault()
    assert restore_text("[AMOUNT_2] (lower amount) wins", v) == "AED 12,000,000 wins"


def test_prose_is_not_rewritten():
    v = _vault()
    text = "Person 1 met the AMOUNT committee on Date 2 [see note]."
    assert restore_text(text, v) == text


def test_calc_over_masked_amounts():
    v, stats = _vault(), RestoreStats()
    assert restore_text("Fee: <calc: [AMOUNT_1] * 0.1>.", v, stats) == "Fee: AED 5,840,500."
    assert restore_text("<calc: [AMOUNT_1] - [AMOUNT_2]>", v) == "AED 46,405,000"
    assert stats.calcs == 1


def test_calc_ratio_of_amounts_has_no_currency():
    # Stress test, 2026-11-09: "The winner bid AED 95.43% of the higher bid".
    v = _vault()  # [AMOUNT_1] AED 58,405,000, [AMOUNT_2] AED 12,000,000
    assert restore_text("<calc: [AMOUNT_2] / [AMOUNT_1] * 100>%", v) == "20.55%"
    assert restore_text("<calc: [AMOUNT_1] / [AMOUNT_1] * 100>%", v) == "100%"
    assert restore_text("<calc: [AMOUNT_1] / 2>", v) == "AED 29,202,500"  # still money
    assert restore_text("<calc: ([AMOUNT_1] - [AMOUNT_2]) * 0.05>", v) == "AED 2,320,250"
    assert restore_text("<calc: [AMOUNT_1] * [AMOUNT_2]>", v) == "700,860,000,000,000"  # money², no unit
    # The precise ratio goes back to the model as its formula, not as a number it never saw.
    ratio = v.token_for("AMOUNT", "20.55")
    assert v.derived_formula(ratio) == "<calc: [AMOUNT_2] / [AMOUNT_1] * 100>"


def test_calc_names_cannot_reach_python():
    v = _vault()
    assert restore_text("<calc: _a0 * 2>", v) == WITHHELD
    assert restore_text("<calc: [AMOUNT_1] + __builtins__>", v) == WITHHELD


def test_calc_rejects_code_and_unknown_tokens():
    v = _vault()
    assert restore_text("<calc: __import__('os').system('x')>", v) == WITHHELD
    assert restore_text("<calc: [PERSON_1] * 2>", v) == WITHHELD
    assert restore_text("<calc: [AMOUNT_1] / 0>", v) == WITHHELD


def test_safe_eval_arithmetic():
    assert safe_eval("(2 + 3) * -4 / 2") == -10.0


def test_tool_arguments_stay_valid_json():
    v, stats = _vault(), RestoreStats()
    args = restore_tool_arguments('{"query": "[ORG_1] contract", "n": 3}', v, stats)
    assert json.loads(args) == {"query": 'Quote "Co" \\ LLC contract', "n": 3}


def _written(args: dict, v: SessionVault | None = None, stats: RestoreStats | None = None) -> str:
    return json.loads(restore_tool_arguments(json.dumps(args), v or _vault(), stats or RestoreStats()))["content"]


def test_a_restored_amount_with_commas_does_not_split_a_csv_field():
    """Found live: write_file(table.csv, "Ostrel Dredging,[AMOUNT_1]") was saved as
    "Ostrel Dredging,AED 76,155,000", three fields where the header has two."""
    import csv
    import io

    stats = RestoreStats()
    out = _written(
        {"path": "users/u1/table.csv", "content": "vendor,bid\n[ORG_1],[AMOUNT_1]\nB,[AMOUNT_2]\n"}, stats=stats
    )
    rows = list(csv.reader(io.StringIO(out)))
    assert rows == [["vendor", "bid"], ['Quote "Co" \\ LLC', "AED 58,405,000"], ["B", "AED 12,000,000"]]
    assert out.endswith("\n") and stats.exact == 3  # each token counted once


def test_a_csv_that_keeps_its_shape_is_written_exactly_as_restored():
    out = _written({"path": "t.csv", "content": "name,note\n[PERSON_1],ok"})
    assert out == "name,note\nAisha Al Suwaidi,ok"  # no quoting added, no final line break added


def test_a_token_inside_a_quoted_field_and_a_tsv_file():
    import csv
    import io

    out = _written({"path": "t.csv", "content": 'k,v\n"[ORG_1] note",1\r\n'})
    assert list(csv.reader(io.StringIO(out, newline=""))) == [["k", "v"], ['Quote "Co" \\ LLC note', "1"]]
    assert "\r\n" in out
    tsv = _written({"path": "t.TSV", "content": "a\tb\n[AMOUNT_1]\t[PERSON_1]"})
    assert tsv == "a\tb\nAED 58,405,000\tAisha Al Suwaidi"  # commas are harmless in a TSV


def test_a_patch_to_a_csv_matches_the_quoted_line_the_file_holds():
    """write_file saved 'X,"AED 58,405,000"'; a patch of that line must find it, so its old and new
    text are restored the same way."""
    args = {"mode": "replace", "path": "t.csv", "old_string": "[ORG_1],[AMOUNT_1]", "new_string": "[ORG_1],[AMOUNT_2]"}
    out = json.loads(restore_tool_arguments(json.dumps(args), _vault(), RestoreStats()))
    assert out["old_string"] == '"Quote ""Co"" \\ LLC","AED 58,405,000"'
    assert out["new_string"] == '"Quote ""Co"" \\ LLC","AED 12,000,000"'
    written = _written({"path": "t.csv", "content": "[ORG_1],[AMOUNT_1]"})
    assert written == out["old_string"]  # what write_file saved is exactly what the patch looks for


def test_only_the_content_of_a_table_file_is_restored_field_by_field():
    md = _written({"path": "t.md", "content": "a,b\n[AMOUNT_1],x"})
    assert md == "a,b\nAED 58,405,000,x"  # not a table file: plain restore
    args = json.loads(
        restore_tool_arguments(
            json.dumps({"path": "t.csv", "content": "a\n1", "note": "[AMOUNT_1],x"}), _vault(), RestoreStats()
        )
    )
    assert args["note"] == "AED 58,405,000,x"


_alphabet = st.sampled_from(
    list("ab xX_[]()<>:*.,0123456789")
    + ["PERSON", "AMOUNT", "[PERSON_1]", "[AMOUNT_1]", " (higher amount)", "<calc: ", "_1", "[ORG 1]"]
)


def test_streaming_never_splits_a_word():
    """Found by the property test: a held-back upper-case run must not split a word."""
    v = _vault()
    r = StreamRestorer(v)
    assert r.feed("PERSON_1PERSON") + r.flush() == restore_text("PERSON_1PERSON", v) == "PERSON_1PERSON"
    r = StreamRestorer(v)  # ...nor a complete formula that holds an unclosed "["
    assert r.feed("<calc: [>") + r.flush() == restore_text("<calc: [>", v) == "[withheld]"


@settings(max_examples=400, deadline=None)
@given(parts=st.lists(_alphabet, max_size=40), cuts=st.lists(st.integers(min_value=0, max_value=400), max_size=12))
def test_streaming_equals_whole_text(parts, cuts):
    """For any text and any chunking, streamed restoration equals restoring the whole text."""
    v = _vault()
    text = "".join(parts)
    expected = restore_text(text, v)
    points = sorted({c % (len(text) + 1) for c in cuts})
    chunks = [text[a:b] for a, b in zip([0, *points], [*points, len(text)], strict=True)]
    r = StreamRestorer(v)
    got = "".join(r.feed(c) for c in chunks) + r.flush()
    assert got == expected
