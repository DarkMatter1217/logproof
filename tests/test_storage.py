"""Saving explanations never loses evaluation rows or hand labels (needs Postgres)."""

import pytest

from logproof.check.checker import CheckResult
from logproof.explain.explainer import Claim, Explanation, HandLabelsInTheWay, save_explanations


def _out(text):
    exp = Explanation("blk_1", "cited", "fake", "fake-model", raw_output=text, valid_json=True, retries=0,
                      claims=[Claim(text, [1], CheckResult("supported"))])
    return {"cited": exp}


def _claims(conn):
    return [r[0] for r in conn.execute("SELECT claim FROM claims ORDER BY claim_id")]


def test_replace_swaps_an_unlabelled_row(pg_schema):
    save_explanations(pg_schema, _out("first"))
    save_explanations(pg_schema, _out("second"))
    assert _claims(pg_schema) == ["second"]


def test_api_mode_keeps_the_stored_row(pg_schema):
    save_explanations(pg_schema, _out("evaluation"))
    assert save_explanations(pg_schema, _out("demo"), replace=False) == {}
    assert _claims(pg_schema) == ["evaluation"]


def test_replace_refuses_to_delete_hand_labels(pg_schema):
    save_explanations(pg_schema, _out("labelled"))
    claim_id = pg_schema.execute("SELECT claim_id FROM claims").fetchone()[0]
    pg_schema.execute("INSERT INTO hand_labels (claim_id, supported, labeled_by) VALUES (%s, true, 'tester')", (claim_id,))
    pg_schema.commit()
    with pytest.raises(HandLabelsInTheWay):
        save_explanations(pg_schema, _out("rerun"))
    assert _claims(pg_schema) == ["labelled"]
    assert pg_schema.execute("SELECT count(*) FROM hand_labels").fetchone()[0] == 1
