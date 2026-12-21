"""FastAPI service (FR11).

    POST /analyze           score a session and return a checked explanation
    GET  /sessions/{id}     a session with its lines, label, score and stored explanations
    GET  /stream            state of the replay worker (for the demo page)
    GET  /metrics/summary   p50/p95 latency, token counts, unsupported-claim rate
    GET  /health
    GET  /                  demo page

OpenAPI docs are served at /docs.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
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
from logproof.db import connect, connect_reader
from logproof.detect.scoring import load_detector
from logproof.explain.explainer import (
    Explainer,
    Explanation,
    fetch_session,
    save_explanations,
)
from logproof.explain.llm import make_client
from logproof.explain.prompts import PROMPT_VERSION
from logproof.hdfs import ParseError, parse_line
from logproof.templates import load_miner

log = logging.getLogger(__name__)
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
    error = False
    try:
        response = await call_next(request)
        error = response.status_code >= 500
        if request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-cache"  # browsers check for a newer page script after a deploy
        return response
    except Exception:
        error = True
        raise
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


class ClaimOut(BaseModel):
    claim: str
    cited_line_ids: list[int]
    verdict: Literal["supported", "unsupported", "unverifiable"]
    shown: bool
    reasons: list[dict]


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
    claims = [ClaimOut(claim=c.claim, cited_line_ids=c.cited_line_ids, verdict=c.check.verdict,
                       shown=c.kept, reasons=c.check.reasons()).model_dump() for c in exp.claims]
    return {
        "variant": exp.variant,
        "model": exp.model,
        "provider": exp.provider,
        "claims": claims,
        "shown_claims": sum(c.kept for c in exp.claims),
        "hidden_claims": sum(not c.kept for c in exp.claims),
        "input_tokens": exp.input_tokens,
        "output_tokens": exp.output_tokens,
    }


def _explain(conn, block_id: str, lines: list[EvidenceLine], variant: str, persist: bool) -> dict:
    explainer = Explainer(make_client(conn=conn))
    out = explainer.explain(block_id, lines)
    if persist:
        # never replace a stored explanation: evaluation rows and their hand labels stay as they are
        save_explanations(conn, out, replace=False)
    cited = out["cited"]
    metrics.record_explanation(
        sum(e.input_tokens for e in out.values()), sum(e.output_tokens for e in out.values()),
        len(cited.claims), sum(not c.check.supported for c in cited.claims),
    )
    return _explanation_out(out[variant])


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


@app.post("/analyze", response_model=AnalyzeResponse)
def analyze(req: AnalyzeRequest):
    detector = load_detector()
    results: list[SessionResult] = []
    note = None
    with connect() as conn:
        if req.block_id:
            row = conn.execute(
                "SELECT event_seq, n_lines, is_anomaly FROM sessions WHERE block_id = %s", (req.block_id,)
            ).fetchone()
            if not row:
                raise HTTPException(404, f"unknown block {req.block_id}")
            seq, n_lines, is_anomaly = row
            score, flagged = detector.score(seq)
            res = SessionResult(block_id=req.block_id, n_lines=n_lines, anomaly_score=score, flagged=flagged,
                                label="Anomaly" if is_anomaly else "Normal")
            if req.explain == "always" or (req.explain == "if_flagged" and flagged):
                with connect_reader() as reader:
                    lines = fetch_session(reader, req.block_id)
                res.explanation = _explain(conn, req.block_id, lines, req.variant, persist=True)
            results.append(res)
        else:
            miner = load_miner(ensure_local(get_settings().drain_state_path))
            groups: dict[str, list] = defaultdict(list)
            for i, raw in enumerate(req.lines, start=1):
                try:
                    groups_line = parse_line(i, raw)
                except ParseError as exc:
                    raise HTTPException(422, str(exc)) from exc
                groups[groups_line.block_id].append(groups_line)
            note = "Line IDs are positions in the submitted list (1-based), not positions in HDFS.log."
            for block_id, parsed in groups.items():
                seq = [miner.match(ln.content) for ln in parsed]
                score, flagged = detector.score(seq)
                res = SessionResult(block_id=block_id, n_lines=len(parsed), anomaly_score=score, flagged=flagged)
                if req.explain == "always" or (req.explain == "if_flagged" and flagged):
                    lines = [EvidenceLine(ln.line_id, ln.ts, ln.level, ln.component, ln.content) for ln in parsed]
                    res.explanation = _explain(conn, block_id, lines, req.variant, persist=False)
                results.append(res)
    return AnalyzeResponse(detector=detector.name, results=results, note=note)


@app.get("/sessions/{block_id}")
def get_session(block_id: str):
    with connect_reader() as conn:
        row = conn.execute(
            "SELECT block_id, first_ts, last_ts, n_lines, is_anomaly, event_seq FROM sessions WHERE block_id = %s",
            (block_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, f"unknown block {block_id}")
        lines = fetch_session(conn, block_id)
        exps = conn.execute(
            "SELECT explanation_id, variant, model, created_at FROM explanations "
            "WHERE block_id = %s AND prompt_version = %s ORDER BY explanation_id",
            (block_id, PROMPT_VERSION),
        ).fetchall()
        explanations = []
        for exp_id, variant, model, created in exps:
            claims = conn.execute(
                "SELECT claim, cited_line_ids, verdict, kept, reasons FROM claims WHERE explanation_id = %s ORDER BY position",
                (exp_id,),
            ).fetchall()
            explanations.append({
                "variant": variant, "model": model, "created_at": created,
                "claims": [{"claim": c, "cited_line_ids": ids, "verdict": v, "shown": k, "reasons": r}
                           for c, ids, v, k, r in claims],
            })
    score, flagged = load_detector().score(row[5])
    return {
        "block_id": row[0], "first_ts": row[1], "last_ts": row[2], "n_lines": row[3],
        "label": "Anomaly" if row[4] else "Normal", "anomaly_score": score, "flagged": flagged,
        "lines": [{"line_id": ln.line_id, "ts": ln.ts, "level": ln.level, "component": ln.component,
                   "content": ln.content} for ln in lines],
        "explanations": explanations,
    }


@app.get("/stream")
def stream_state(limit: int = 25):
    with connect_reader() as conn:
        status = conn.execute(
            "SELECT lines_read, sessions_closed, sessions_flagged, rate_target, rate_actual, current_log_ts, "
            "started_at, updated_at, running, mean_decision_ms FROM stream_status WHERE id = 1"
        ).fetchone()
        flagged = conn.execute(
            "SELECT block_id, n_lines, score, closed_log_ts, decision_ms FROM stream_sessions "
            "WHERE flagged ORDER BY closed_at DESC LIMIT %s",
            (limit,),
        ).fetchall()
        recent = conn.execute(
            "SELECT l.line_id, l.ts, l.level, l.content FROM lines l "
            "WHERE l.line_id <= COALESCE((SELECT last_line_id FROM stream_status WHERE id = 1), 0) "
            "ORDER BY l.line_id DESC LIMIT 12"
        ).fetchall()
    if not status:
        return {"running": False, "message": "replay worker has not started"}
    keys = ["lines_read", "sessions_closed", "sessions_flagged", "rate_target", "rate_actual", "current_log_ts",
            "started_at", "updated_at", "running", "mean_decision_ms"]
    return {
        **dict(zip(keys, status, strict=True)),
        "flagged": [{"block_id": b, "n_lines": n, "score": s, "closed_log_ts": t, "decision_ms": d}
                    for b, n, s, t, d in flagged],
        "recent_lines": [{"line_id": i, "ts": t, "level": lv, "content": c} for i, t, lv, c in reversed(recent)],
    }


@app.get("/metrics/summary")
def metrics_summary():
    return metrics.summary()


@app.exception_handler(FileNotFoundError)
async def missing_artifact(_request: Request, exc: FileNotFoundError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})
