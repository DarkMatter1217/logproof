"""Labels follow the claim text, not its ID, and filled sheets are never overwritten."""

import csv
from contextlib import nullcontext

import pytest

from logproof import evaluate
from logproof.check.checker import CheckResult
from logproof.explain.explainer import Claim, Explanation, save_explanations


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
