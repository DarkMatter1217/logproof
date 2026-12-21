import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from logproof.api.app import AnalyzeRequest, app
from logproof.metrics import record_request, summary


def test_analyze_request_needs_exactly_one_input():
    assert AnalyzeRequest(block_id="blk_1").block_id == "blk_1"
    assert AnalyzeRequest(lines=["x"]).lines == ["x"]
    with pytest.raises(ValidationError):
        AnalyzeRequest()
    with pytest.raises(ValidationError):
        AnalyzeRequest(block_id="blk_1", lines=["x"])


def test_analyze_request_defaults_to_the_repaired_variant():
    assert AnalyzeRequest(block_id="blk_1").variant == "cited_repaired"


def test_metrics_summary_reports_p95(capsys):
    for ms in range(1, 101):
        record_request("/x", float(ms), error=ms == 100)
    s = summary()
    assert s["latency_ms"]["p95"] >= 95
    assert s["errors"] >= 1
    # every request also prints one CloudWatch EMF line
    assert '"Namespace": "LogProof"' in capsys.readouterr().out


def test_browsers_check_for_a_newer_page_script():
    response = TestClient(app).get("/static/app.js")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
