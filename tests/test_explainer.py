import json
from datetime import datetime

import pytest

from logproof.check.checker import EvidenceLine
from logproof.config import Settings
from logproof.explain.explainer import Explainer, InvalidOutput, parse_claims
from logproof.explain.llm import BedrockClient, CachedClient, FakeClient
from logproof.explain.prompts import render_session, split_sentences

LINES = [
    EvidenceLine(1, datetime(2008, 11, 9, 20, 0, 0), "INFO", "dfs.FSNamesystem",
                 "BLOCK* NameSystem.allocateBlock: /a/b. blk_5"),
    EvidenceLine(2, datetime(2008, 11, 9, 20, 0, 4), "INFO", "dfs.DataNode$DataXceiver",
                 "writeBlock blk_5 received exception java.io.IOException: Could not read from stream"),
]


def _claims(*items):
    return json.dumps({"claims": [{"claim": c, "cited_line_ids": ids} for c, ids in items]})


def test_parse_claims_accepts_fenced_json_and_l_prefixed_ids():
    text = "```json\n" + json.dumps({"claims": [{"claim": "x", "cited_line_ids": ["L12", 13]}]}) + "\n```"
    assert parse_claims(text) == [("x", [12, 13])]


@pytest.mark.parametrize("bad", ["not json", "[]", '{"claims": [{"text": "x"}]}', '{"claims": [{"claim": "x", "cited_line_ids": ["abc"]}]}'])
def test_parse_claims_rejects_bad_output(bad):
    with pytest.raises(InvalidOutput):
        parse_claims(bad)


def test_split_sentences_keeps_dotted_java_names_together():
    text = "The write hit java.io.IOException at 20:00:04. Then nothing else happened! Done?"
    assert split_sentences(text) == ["The write hit java.io.IOException at 20:00:04.",
                                     "Then nothing else happened!", "Done?"]


def test_render_session_shows_line_ids():
    text = render_session("blk_5", LINES)
    assert "L1 | 2008-11-09 20:00:00 | INFO" in text and "L2 |" in text


def test_render_session_shortens_long_sessions_but_keeps_unusual_lines():
    many = [EvidenceLine(i, datetime(2008, 11, 9, 20, 0, 0), "INFO", "dfs.DataNode",
                         f"10.0.0.{i % 200}:50010 Served block blk_5 to /10.0.0.9") for i in range(1, 200)]
    many.append(EvidenceLine(500, datetime(2008, 11, 9, 20, 1, 0), "WARN", "dfs.DataNode",
                             "Got exception while serving blk_5"))
    text = render_session("blk_5", many)
    assert "L500 |" in text
    assert "more routine lines like" in text
    assert text.count("\n") < 40


def test_explainer_runs_all_variants_and_repairs_failed_claims():
    fake = FakeClient([
        "The write failed with an IOException. The disk was full.",                          # plain
        _claims(("The write failed with an IOException.", [2]),                            # cited
                ("The block was allocated after the write failed.", [1, 2])),
        _claims(("The block was allocated before the write failed.", [1, 2])),             # repair
    ])
    out = Explainer(CachedClient(fake, conn=None, settings=Settings())).explain("blk_5", LINES)

    plain = out["plain"]
    assert [c.check.verdict for c in plain.claims] == ["supported", "unsupported"]
    assert all(c.kept for c in plain.claims)  # plain shows everything

    cited = out["cited"]
    assert [c.check.verdict for c in cited.claims] == ["supported", "unsupported"]
    assert len(out["cited_checked"].shown) == 1

    repaired = out["cited_repaired"]
    assert [c.kept for c in repaired.claims] == [True, True]
    # the repair prompt told the model what was wrong
    assert "opposite order" in fake.calls[2][1]


def test_invalid_json_is_retried_and_logged():
    fake = FakeClient(["plain text.", "oops not json", _claims(("The write failed.", [2]))])
    out = Explainer(CachedClient(fake, conn=None, settings=Settings())).explain("blk_5", LINES)
    assert out["cited"].retries == 1
    assert out["cited"].valid_json
    assert "could not be used" in fake.calls[2][1]


def test_bedrock_client_forces_the_schema_tool():
    class Stub:
        def converse(self, **kwargs):
            self.kwargs = kwargs
            return {"output": {"message": {"content": [{"toolUse": {"input": {"claims": []}}}]}},
                    "usage": {"inputTokens": 10, "outputTokens": 3}}

    stub = Stub()
    client = BedrockClient(Settings(llm_model="some-model"), client=stub)
    resp = client.complete("sys", "user", {"type": "object"})
    assert json.loads(resp.text) == {"claims": []}
    assert stub.kwargs["toolConfig"]["toolChoice"] == {"tool": {"name": "submit"}}
    assert resp.input_tokens == 10
