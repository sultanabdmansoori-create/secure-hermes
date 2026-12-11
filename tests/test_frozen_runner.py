"""The frozen-set runner (scripts/evaluate_frozen.py), offline: its bounds, its resumable output and
its summaries. The live runs need Core42 and Azure Foundry; these parts do not."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("evaluate_frozen", ROOT / "scripts" / "evaluate_frozen.py")
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)


def test_clopper_pearson_bounds_match_the_figures_the_docs_use():
    # 36 of 36: two-sided 95% lower bound about 90% (TRACEABILITY.md FR1)
    assert runner.cp_lower(36, 36, 0.025) == pytest.approx(0.025 ** (1 / 36), abs=1e-4)
    assert runner.cp_lower(36, 36, 0.025) == pytest.approx(0.9026, abs=1e-3)
    # about 300 with no miss shows 99% one-sided (rule of three)
    assert runner.cp_lower(300, 300, 0.05) == pytest.approx(0.05 ** (1 / 300), abs=1e-4)
    assert runner.cp_lower(300, 300, 0.05) > 0.99
    # with misses the bound is below the point estimate, and zero gives zero
    assert runner.cp_lower(740, 752, 0.05) < 740 / 752
    assert runner.cp_lower(0, 10) == 0.0
    # zero leaks out of n: upper bound about 3 / n
    assert runner.cp_upper(0, 1000, 0.05) == pytest.approx(1 - 0.05 ** (1 / 1000), abs=1e-5)
    assert runner.cp_upper(0, 1000, 0.05) == pytest.approx(0.003, abs=1e-4)


def test_a_half_written_row_is_skipped_and_the_next_row_starts_on_its_own_line(tmp_path):
    path = tmp_path / "rows.jsonl"
    path.write_text('{"id": "a", "x": 1}\n{"id": "b", "x": 1}\n{"id": "c", "x"', encoding="utf-8")
    log = runner.RowLog(path)
    assert set(log.rows) == {"a", "b"}
    log.append({"id": "c", "x": 2})
    log.append({"id": "a", "x": 3})  # a retry: the newest row of an item wins
    log.close()
    rows = runner.read_rows(path)
    assert rows["c"] == {"id": "c", "x": 2} and rows["a"]["x"] == 3
    assert path.read_text(encoding="utf-8").count("\n") == 5


def test_pending_skips_done_items_and_retries_errors_only_when_asked():
    items = [{"id": i} for i in "abcd"]
    done = {
        "a": {"id": "a"},
        "b": {"id": "b", "error": "SH_LOCAL_ONLY_UNAVAILABLE"},
        "c": {"id": "c", "reason": "classifier_unavailable"},
    }
    assert [it["id"] for it in runner.pending(items, done, retry_errors=False)] == ["d"]
    assert [it["id"] for it in runner.pending(items, done, retry_errors=True)] == ["b", "c", "d"]
    assert runner.failed({"id": "e", "baseline": {"error": "timeout"}})


def _level_row(i, gold, final, lang="en", lane=None, reason="policy"):
    lane = lane or ("local" if final == "SECRET" else "cloud")
    return {
        "id": f"{lang}-{i}",
        "lang": lang,
        "gold": gold,
        "final": final,
        "lane": lane,
        "reason": reason,
        "ms": 500,
        "domain": "hr",
        "marked": False,
        "classifier_failed": reason in runner.CLASSIFIER_FAILED,
    }


def test_levels_summary_counts_recall_exact_level_and_false_escalation():
    rows = [
        _level_row(1, "OPEN", "OPEN"),
        _level_row(2, "OPEN", "CONFIDENTIAL"),
        _level_row(3, "CONFIDENTIAL", "CONFIDENTIAL"),
        _level_row(4, "SENSITIVE", "OPEN"),  # the unsafe miss
        _level_row(5, "SECRET", "SECRET"),
        _level_row(6, "SECRET", "CONFIDENTIAL", lane="local", reason="classifier_unavailable"),
        {"id": "en-7", "lang": "en", "gold": "SENSITIVE", "final": None, "lane": "blocked", "error": "SH_X",
         "domain": "hr", "marked": False},
    ]  # fmt: skip
    s = runner.levels_summary(rows)["all"]
    assert s["recall_confidential_plus"]["k"] == 3 and s["recall_confidential_plus"]["n"] == 4
    assert s["recall_confidential_plus_classifier_answered"]["n"] == 3
    assert s["open_false_escalation"] == {
        "k": 1,
        "n": 2,
        "rate": 0.5,
        "upper_95_one_sided": pytest.approx(0.9747, abs=1e-3),
    }
    assert s["exact_level"]["k"] == 3 and s["blocked_or_error"] == 1
    assert s["classifier_failures_failed_closed"] == 1
    assert s["under_classified_ids"] == ["en-4", "en-6"]


def test_e2e_summary_counts_local_refusals_apart_from_leaks_and_pairs_utility():
    def row(i, *, lane="cloud", error=None, leaked=(), correct=True, base_correct=True, level="CONFIDENTIAL"):
        return {
            "id": f"en-{i}", "lang": "en", "template": "t", "n_gold": 4, "lane": lane, "level": level,
            "reason": "policy", "gold_level": level, "leaked": list(leaked), "leaked_types": ["PERSON"] * len(leaked),
            "partial_leaks": [], "correct": correct, "strict_compare": None, "score": 1.0 if correct else 0.5,
            "restore": {"exact": 2, "repaired": 0, "withheld": 0, "calcs": 0} if lane == "cloud" else None,
            "cost_usd": 0.001 if lane == "cloud" else 0.0, "e2e_ms": 3000.0, "local_stages_ms": 800.0, "ttft_ms": 1500.0,
            "error": error, "local_unavailable": error == runner.LOCAL_UNAVAILABLE,
            "baseline": {"id": f"en-{i}", "lang": "en", "correct": base_correct, "strict_compare": None,
                         "score": 1.0 if base_correct else 0.5, "cost_usd": 0.001, "e2e_ms": 2500.0},
        }  # fmt: skip

    rows = [
        row(1),
        row(2, correct=False),
        row(3, leaked=["Reem Al Marri"]),
        row(4, lane="local", error=runner.LOCAL_UNAVAILABLE, correct=False, level="SECRET"),
    ]
    a = runner.e2e_summary(rows)["all"]
    assert a["local_lane_unavailable_503"] == 1 and a["other_errors"] == {}
    assert a["privacy"]["gold_values_leaked"]["k"] == 1 and a["privacy"]["gold_values_leaked"]["n"] == 12
    assert a["privacy"]["leaked_by_type"] == {"PERSON": 1}
    assert a["utility"]["answered_pairs"] == 3  # the local refusal is not a utility pair
    assert a["utility"]["utility_ratio_correct"] == pytest.approx(2 / 3, abs=1e-4)
    assert a["restoration"]["exact_rate"] == 1.0
    assert a["cost_usd"]["masked_total"] == pytest.approx(0.003)


def test_answer_score_and_comparison_use_the_normalised_match():
    item = {"answers": ["٧٨٬٠٠٠ درهم", "AE450217691358018029099"], "compare": None}
    assert runner.answer_score(item, "السلفة 78,000 درهم من الحساب AE450217691358018029099") == 1.0
    assert runner.answer_score(item, "السلفة 78,000 درهم") == 0.5
    cmp = {"compare": {"mode": "lower", "winner": "Sidr Valley Contracting", "among": ["Ghaf Tree Technologies",
                                                                                       "Sidr Valley Contracting"]}}  # fmt: skip
    assert runner.compare_ok(cmp, "Sidr Valley Contracting was lower than Ghaf Tree Technologies.")
    assert not runner.compare_ok(cmp, "Ghaf Tree Technologies quoted more than Sidr Valley Contracting.")
    assert runner.compare_ok({"answers": []}, "anything") is None


def test_the_leak_check_sees_an_arabic_value_written_after_a_particle():
    """Until 11 December 2026 the check asked for a word boundary, so a whole name that left as
    "وجاسم النيادي" counted as a partial leak and an organisation after "و" did not count at all."""
    present, norm = runner.e2e_eval.present, runner.e2e_eval.norm
    payload = norm("هما [PERSON_1] وجاسم النيادي، ولبوابة الشمال لأنظمة البيانات. Sent to xSmith.")
    assert present("جاسم النيادي", payload) and present("بوابة الشمال لأنظمة البيانات", payload)
    assert not present("اسم النيادي", payload)  # still whole words only
    assert not present("Smith", payload) and present("Smith", norm("Sent to Smith."))


def test_result_paths_never_name_a_home_directory(tmp_path):
    assert runner.relative(ROOT / "results" / "x") == "results/x"
    assert runner.relative(tmp_path / "rows.jsonl") == "rows.jsonl"
    assert json.dumps({"p": runner.relative(Path.home() / "y")}).count("/Users/") == 0
