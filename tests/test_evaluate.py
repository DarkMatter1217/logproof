"""Grounding report maths on hand-made rows (no database), and hand labels (some tests need Postgres)."""

import csv
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from logproof import evaluate
from logproof.check.checker import CheckResult
from logproof.explain.explainer import Claim, Explanation, save_explanations


def _row(eid, variant, cid, verdict, kept, human=None):
    return {"block_id": "blk_1", "variant": variant, "valid_json": True, "retries": 0, "input_tokens": 100,
            "output_tokens": 50, "latency_ms": 1000, "explanation_id": eid, "claim_id": cid, "claim": f"claim {cid}",
            "verdict": verdict, "kept": kept, "label": human, "labeled_by": "tester" if human is not None else None}


ROWS = [
    # plain: everything is shown
    _row(1, "plain", 1, "supported", True, human=True),
    _row(1, "plain", 2, "supported", True),
    _row(1, "plain", 3, "unsupported", True, human=False),
    _row(1, "plain", 4, "unsupported", True),
    # cited: the checker calls claim 6 unverifiable, the labeller says it is supported
    _row(2, "cited", 5, "supported", True, human=True),
    _row(2, "cited", 6, "unverifiable", True, human=True),
    # cited + checker hides what the checker does not support
    _row(3, "cited_checked", 7, "supported", True),
    _row(3, "cited_checked", 8, "unverifiable", False),
    _row(4, "cited_repaired", 9, "supported", True),
]


def test_checker_quality_uses_the_two_sampling_groups():
    q = evaluate._checker_quality(ROWS)
    assert q["n"] == 4
    assert q["precision"] == 1.0
    assert q["rejection_precision"] == 0.5
    assert q["group_rate"] == {"supported": 1.0, "not_supported": 0.5}
    assert q["raw_agreement"] == 0.75
    # 4 of the 7 plain, cited and repaired claims are supported
    assert q["recall_weighted"] == pytest.approx((4 / 7) / (4 / 7 + 3 / 7 * 0.5))


def test_no_hand_labels_means_no_quality_and_no_estimate(monkeypatch):
    unlabelled = [{**r, "label": None} for r in ROWS]
    assert evaluate._checker_quality(unlabelled) is None
    m = _metrics(monkeypatch, unlabelled)
    assert "estimated_true_supported_shown_rate" not in m["variants"]["plain"]


def _metrics(monkeypatch, rows, tmp_path=None):
    settings = SimpleNamespace(results_dir=tmp_path, llm_price_input_per_mtok=1.0, llm_price_output_per_mtok=2.0)
    monkeypatch.setattr(evaluate, "get_settings", lambda: settings)
    monkeypatch.setattr(evaluate, "connect", lambda: nullcontext(None))
    monkeypatch.setattr(evaluate, "_load_claims", lambda conn, model, blocks: rows)
    return evaluate.compute_metrics("fake", "fake-model", ["blk_1"])


def test_estimates_correct_the_checker_with_hand_labels(monkeypatch):
    v = _metrics(monkeypatch, ROWS)["variants"]
    # plain shows 2 supported (really supported with rate 1.0) and 2 unsupported (rate 0.5)
    assert v["plain"]["supported_shown_rate"] == 0.5
    assert v["plain"]["estimated_true_supported_shown_rate"] == 0.75
    assert v["plain"]["estimated_unsupported_shown_per_explanation"] == 1.0
    assert v["cited_checked"]["claims_shown"] == 1
    assert v["cited_checked"]["estimated_true_supported_shown_rate"] == 1.0
    assert v["cited_checked"]["estimated_unsupported_shown_per_explanation"] == 0.0
    assert v["cited_checked"]["explanations_with_a_shown_claim"] == 1.0
    # 100 input tokens at $1 and 50 output tokens at $2 per million
    assert v["plain"]["cost_usd_per_explanation"] == pytest.approx(0.0002)


def test_report_shows_the_corrected_columns(monkeypatch, tmp_path):
    m = _metrics(monkeypatch, ROWS, tmp_path)
    assert not list(tmp_path.iterdir())  # computing the numbers writes nothing
    text = evaluate.write_grounding_report(m).read_text()
    assert "Estimated unsupported shown per explanation" in text
    assert "| Plain LLM (no citations) | 50.0% | 75.0% | 1.00 |" in text
    assert "$0.00020 |" in text and "$1 per million input tokens" in text
    assert (tmp_path / "grounding.json").exists()


def test_cached_answers_do_not_pull_the_llm_time_down(monkeypatch, tmp_path):
    cached = {**_row(5, "plain", 10, "supported", True), "latency_ms": 0}
    m = _metrics(monkeypatch, [*ROWS, cached], tmp_path)
    assert m["variants"]["plain"]["explanations"] == 2
    assert m["variants"]["plain"]["explanations_timed"] == 1
    assert m["variants"]["plain"]["latency_ms_per_timed_explanation"] == 1000
    assert "| 1.0 s (1) |" in evaluate.write_grounding_report(m).read_text()


def test_variant_without_its_own_call_has_no_time(monkeypatch, tmp_path):
    own = {"cited_checked": {"latency_ms": 0, "input_tokens": 0, "output_tokens": 0}, "cited": {"latency_ms": 0}}
    rows = [{**r, **own.get(r["variant"], {})} for r in ROWS]
    m = _metrics(monkeypatch, rows, tmp_path)
    assert m["variants"]["cited_checked"]["latency_ms_per_timed_explanation"] is None
    text = evaluate.write_grounding_report(m).read_text()
    assert "| Cited + checker | 1 | 0 | 1 | 100.0% | 0 | 0 | 0 | no extra call |" in text
    assert "| Cited (all claims shown) | 1 | 0 | 1 | 100.0% | 0 | 100 | 50 | all cached |" in text


def test_wilson_interval_matches_known_values():
    low, high = evaluate.wilson_interval(18, 25)
    assert (round(low, 3), round(high, 3)) == (0.524, 0.857)
    assert evaluate.wilson_interval(0, 0) == (0.0, 1.0)
    low, high = evaluate.wilson_interval(8, 8)
    assert high == 1.0 and round(low, 3) == 0.676


def test_agreement_per_variant_counts_both_groups():
    per = evaluate._checker_quality(ROWS)["per_variant"]
    assert per["plain"] == {"supported_n": 1, "supported_agree": 1, "rejected_n": 1, "rejected_agree": 1}
    assert per["cited"] == {"supported_n": 1, "supported_agree": 1, "rejected_n": 1, "rejected_agree": 0}
    assert per["cited_repaired"]["supported_n"] == 0


# Labels follow the claim text, not its ID, and filled sheets are never overwritten.


def _save(conn, block, texts):
    claims = [Claim(t, [5], CheckResult("supported")) for t in texts]
    save_explanations(conn, {"cited": Explanation(block, "cited", "fake", evaluate.get_settings().llm_model, "raw", True, 0, claims)})


def _sheet(path, rows):
    with path.open("w", newline="") as handle:
        w = csv.writer(handle)
        w.writerow(["claim_id", "block_id", "claim", "cited_line_ids", "evidence_lines", evaluate.LABEL_COLUMN, "note"])
        w.writerows(rows)


def test_labels_land_on_the_right_claim_when_ids_differ(pg_schema, tmp_path, monkeypatch):
    monkeypatch.setattr(evaluate, "connect", lambda: nullcontext(pg_schema))
    _save(pg_schema, "blk_1", ["first", "second"])
    sheet = tmp_path / "hand_labels.csv"
    # claim_id 1 is "first" here, but the sheet says 1 belongs to "second"
    _sheet(sheet, [[1, "blk_1", "second", "5", "RAW LINE", "no", "why"], [2, "blk_1", "first", "5", "RAW LINE", "", ""]])
    query = "SELECT c.claim, h.supported, h.labeled_by FROM hand_labels h JOIN claims c USING (claim_id)"
    assert evaluate.import_labels(sheet, "tester") == 1
    assert pg_schema.execute(query).fetchall() == [("second", False, "tester")]
    # the committed copy has no raw log lines and gives the same labels back
    copy = tmp_path / "hand_labels.json"
    assert "RAW LINE" not in copy.read_text()
    pg_schema.execute("DELETE FROM hand_labels")
    assert evaluate.import_labels(copy, "ignored") == 1
    assert pg_schema.execute(query).fetchall() == [("second", False, "tester")]


def test_label_without_a_matching_claim_is_skipped(pg_schema, tmp_path, monkeypatch):
    monkeypatch.setattr(evaluate, "connect", lambda: nullcontext(pg_schema))
    sheet = tmp_path / "hand_labels.csv"
    _sheet(sheet, [[1, "blk_9", "gone", "5", "", "yes", ""]])
    assert evaluate.import_labels(sheet, "tester") == 0


def test_filled_sheet_is_not_overwritten(tmp_path):
    sheet = tmp_path / "hand_labels.csv"
    evaluate.refuse_to_overwrite_filled(sheet, evaluate.LABEL_COLUMN)  # missing file is fine
    _sheet(sheet, [[1, "blk_1", "c", "5", "", "", ""]])
    evaluate.refuse_to_overwrite_filled(sheet, evaluate.LABEL_COLUMN)  # blank sheet is fine
    _sheet(sheet, [[1, "blk_1", "c", "5", "", "yes", ""]])
    with pytest.raises(FileExistsError):
        evaluate.refuse_to_overwrite_filled(sheet, evaluate.LABEL_COLUMN)
