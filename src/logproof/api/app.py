"""FastAPI service (FR11).

    POST /analyze           score a session and return a checked explanation
    GET  /sessions/{id}     a session with its lines, label, score and stored explanations
    GET  /stream            state of the replay worker (for the demo page)
    GET  /metrics/summary   p50/p95 latency, token counts, unsupported-claim rate
    GET  /health
    GET  /                  demo page

OpenAPI docs are served at /docs.
"""

import time
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from logproof import metrics
from logproof.artifacts import ensure_local
from logproof.check.checker import EvidenceLine
from logproof.config import get_settings
from logproof.db import connect, connect_reader, fetch_dicts
from logproof.detect.scoring import load_detector
from logproof.explain.explainer import Explainer, Explanation, fetch_session, save_explanations
from logproof.explain.llm import make_client
from logproof.explain.prompts import PROMPT_VERSION
from logproof.hdfs import ParseError, parse_line
from logproof.templates import load_miner

STATIC = Path(__file__).parent / "static"

app = FastAPI(
    title="LogProof",
    version="0.1.0",
    description="Flags failing HDFS block sessions and explains them with claims that cite log lines. "
                "Every claim is checked against the cited lines; unsupported claims are flagged and hidden.",
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def timing(request: Request, call_next):
    started = time.perf_counter()
    error = True  # stays True if the request raises
    try:
        response = await call_next(request)
        error = response.status_code >= 500
        if request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-cache"  # browsers check for a newer page script after a deploy
        return response
    finally:
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        if not path.startswith("/static"):
            metrics.record_request(path, (time.perf_counter() - started) * 1000, error)


# ---------------------------------------------------------------------------
# Schemas


class AnalyzeRequest(BaseModel):
    block_id: str | None = Field(None, description="A block ID already stored in the database, e.g. blk_-1608999687919862906")
    lines: list[str] | None = Field(None, description="Raw HDFS log lines. They are parsed and grouped by block ID.")
    variant: Literal["plain", "cited", "cited_checked", "cited_repaired"] = "cited_repaired"
    explain: Literal["if_flagged", "always", "never"] = "if_flagged"

    @model_validator(mode="after")
    def one_input(self):
        if bool(self.block_id) == bool(self.lines):
            raise ValueError("send either block_id or lines, not both")
        return self


class SessionResult(BaseModel):
    block_id: str
    n_lines: int
    anomaly_score: float
    flagged: bool
    label: str | None = None
    explanation: dict | None = None


class AnalyzeResponse(BaseModel):
    detector: str
    results: list[SessionResult]
    note: str | None = None


# ---------------------------------------------------------------------------
# Helpers


def _explanation_out(exp: Explanation) -> dict:
    return {
        "variant": exp.variant,
        "model": exp.model,
        "provider": exp.provider,
        "claims": [{"claim": c.claim, "cited_line_ids": c.cited_line_ids, "verdict": c.check.verdict,
                    "shown": c.kept, "reasons": c.check.reasons()} for c in exp.claims],
        "shown_claims": len(exp.shown),
        "hidden_claims": len(exp.claims) - len(exp.shown),
        "input_tokens": exp.input_tokens,
        "output_tokens": exp.output_tokens,
    }


def _explain(conn, block_id: str, lines: list[EvidenceLine], variant: str, persist: bool) -> dict:
    out = Explainer(make_client(conn=conn)).explain(block_id, lines)
    if persist:
        # never replace a stored explanation: evaluation rows and their hand labels stay as they are
        save_explanations(conn, out, replace=False)
    cited = out["cited"]
    metrics.record_explanation(
        sum(e.input_tokens for e in out.values()), sum(e.output_tokens for e in out.values()),
        len(cited.claims), sum(not c.check.supported for c in cited.claims),
    )
    return _explanation_out(out[variant])


def _analyze_session(conn, req: AnalyzeRequest, block_id: str, templates: list[int],
                     label: str | None = None, lines: list[EvidenceLine] | None = None) -> SessionResult:
    """Score one session and explain it if the request asks for that.

    Without `lines` the block is a stored one: its lines are read from the
    database and the explanation is saved there.
    """
    score, flagged = load_detector().score(templates)
    result = SessionResult(block_id=block_id, n_lines=len(templates), anomaly_score=score, flagged=flagged, label=label)
    if req.explain == "always" or (req.explain == "if_flagged" and flagged):
        stored = lines is None
        if stored:
            with connect_reader() as reader:
                lines = fetch_session(reader, block_id)
        result.explanation = _explain(conn, block_id, lines, req.variant, persist=stored)
    return result


# ---------------------------------------------------------------------------
# Routes


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    with connect_reader() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/analyze")
def analyze(req: AnalyzeRequest) -> AnalyzeResponse:
    with connect() as conn:
        if req.block_id:
            row = conn.execute("SELECT event_seq, is_anomaly FROM sessions WHERE block_id = %s", (req.block_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"unknown block {req.block_id}")
            templates, is_anomaly = row
            results = [_analyze_session(conn, req, req.block_id, templates, label="Anomaly" if is_anomaly else "Normal")]
            return AnalyzeResponse(detector=load_detector().name, results=results)

        sessions: dict[str, list[EvidenceLine]] = defaultdict(list)
        for i, raw in enumerate(req.lines, start=1):
            try:
                line = parse_line(i, raw)
            except ParseError as exc:
                raise HTTPException(422, str(exc)) from exc
            sessions[line.block_id].append(EvidenceLine(i, line.ts, line.level, line.component, line.content))
        miner = load_miner(ensure_local(get_settings().drain_state_path))
        results = [_analyze_session(conn, req, block_id, [miner.match(ln.content) for ln in lines], lines=lines)
                   for block_id, lines in sessions.items()]
    return AnalyzeResponse(detector=load_detector().name, results=results,
                           note="Line IDs are positions in the submitted list (1-based), not positions in HDFS.log.")


@app.get("/sessions/{block_id}")
def get_session(block_id: str):
    with connect_reader() as conn:
        found = fetch_dicts(
            conn, "SELECT block_id, first_ts, last_ts, n_lines, is_anomaly, event_seq FROM sessions WHERE block_id = %s",
            (block_id,))
        if not found:
            raise HTTPException(404, f"unknown block {block_id}")
        lines = fetch_session(conn, block_id)
        explanations = fetch_dicts(
            conn, "SELECT explanation_id, variant, model, created_at FROM explanations "
                  "WHERE block_id = %s AND prompt_version = %s ORDER BY explanation_id",
            (block_id, PROMPT_VERSION))
        for exp in explanations:
            exp["claims"] = fetch_dicts(
                conn, "SELECT claim, cited_line_ids, verdict, kept AS shown, reasons FROM claims "
                      "WHERE explanation_id = %s ORDER BY position",
                (exp.pop("explanation_id"),))
    session = found[0]
    score, flagged = load_detector().score(session.pop("event_seq"))
    label = "Anomaly" if session.pop("is_anomaly") else "Normal"
    return {**session, "label": label, "anomaly_score": score, "flagged": flagged,
            "lines": [asdict(ln) for ln in lines], "explanations": explanations}


@app.get("/stream")
def stream_state(limit: int = 25):
    with connect_reader() as conn:
        status = fetch_dicts(
            conn, "SELECT lines_read, sessions_closed, sessions_flagged, rate_target, rate_actual, current_log_ts, "
                  "started_at, updated_at, running, mean_decision_ms FROM stream_status WHERE id = 1")
        flagged = fetch_dicts(
            conn, "SELECT block_id, n_lines, score, closed_log_ts, decision_ms FROM stream_sessions "
                  "WHERE flagged ORDER BY closed_at DESC LIMIT %s",
            (limit,))
        newest_first = fetch_dicts(
            conn, "SELECT line_id, ts, level, content FROM lines "
                  "WHERE line_id <= COALESCE((SELECT last_line_id FROM stream_status WHERE id = 1), 0) "
                  "ORDER BY line_id DESC LIMIT 12")
    if not status:
        return {"running": False, "message": "replay worker has not started"}
    return {**status[0], "flagged": flagged, "recent_lines": newest_first[::-1]}


@app.get("/metrics/summary")
def metrics_summary():
    return metrics.summary()


@app.exception_handler(FileNotFoundError)
async def missing_artifact(_request: Request, exc: FileNotFoundError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})
