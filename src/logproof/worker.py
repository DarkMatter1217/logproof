"""Replay worker (FR1, NFR11).

Reads HDFS.log at a chosen rate, parses each line and finds its template with
the saved Drain3 model (the same streaming path a live system would use),
keeps every block session open while lines arrive, and scores a session with
the detector once it goes quiet.

When is a session finished? HDFS does not log an "end of block" event, so a
session is scored once no line for that block has arrived for `idle_seconds`
of log time. Blocks often wake up again much later (for example when the
block is deleted hours after it was written), so the worker keeps every
block's full history and re-scores the whole block each time it goes quiet
again. The latest decision wins. Remaining open sessions are scored at the end
of the replay.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from logproof import metrics
from logproof.artifacts import ensure_local
from logproof.config import get_settings
from logproof.db import connect
from logproof.detect.scoring import load_detector
from logproof.hdfs import parse_line
from logproof.replay import iter_raw_lines, replay
from logproof.templates import load_miner

log = logging.getLogger(__name__)


@dataclass
class OpenSession:
    first_line_id: int
    last_line_id: int
    last_ts: datetime
    templates: list[int] = field(default_factory=list)


@dataclass
class WorkerStats:
    lines: int = 0
    closed: int = 0
    flagged: int = 0
    decision_ms_total: float = 0.0
    started: float = field(default_factory=time.monotonic)

    @property
    def rate(self) -> float:
        return self.lines / max(time.monotonic() - self.started, 1e-9)

    @property
    def mean_decision_ms(self) -> float:
        return self.decision_ms_total / self.closed if self.closed else 0.0


def run_worker(rate: float = 500.0, start: int = 1, limit: int | None = None,
               idle_seconds: float = 120.0, flush_every: int = 2000, reset: bool = True) -> WorkerStats:
    settings = get_settings()
    miner = load_miner(ensure_local(settings.drain_state_path))
    detector = load_detector()
    open_sessions: dict[str, OpenSession] = {}
    history: dict[str, OpenSession] = {}  # full history per block, kept after it goes quiet
    flagged_blocks: set[str] = set()
    stats = WorkerStats()
    pending: list[tuple] = []
    idle = timedelta(seconds=idle_seconds)
    current_ts: datetime | None = None
    last_line_id = None

    with connect() as conn:
        if reset:
            conn.execute("TRUNCATE stream_sessions")
        conn.execute(
            "INSERT INTO stream_status (id, running, rate_target) VALUES (1, true, %s) "
            "ON CONFLICT (id) DO UPDATE SET running = true, lines_read = 0, sessions_closed = 0, "
            "sessions_flagged = 0, rate_target = EXCLUDED.rate_target, started_at = now(), updated_at = now()",
            (rate,),
        )
        conn.commit()

        def close_many(items: list[tuple[str, OpenSession]]) -> None:
            """Score a batch of quiet sessions in one model call."""
            if not items:
                return
            t0 = time.perf_counter()
            results = detector.score_many([sess.templates for _, sess in items])
            ms_each = (time.perf_counter() - t0) * 1000 / len(items)
            for (block_id, sess), (score, flagged) in zip(items, results, strict=True):
                stats.closed += 1
                if flagged:
                    flagged_blocks.add(block_id)
                else:
                    flagged_blocks.discard(block_id)
                stats.decision_ms_total += ms_each
                pending.append((block_id, sess.first_line_id, sess.last_line_id, len(sess.templates), score,
                                flagged, sess.last_ts, ms_each))
            stats.flagged = len(flagged_blocks)

        def flush() -> None:
            if pending:
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO stream_sessions (block_id, first_line_id, last_line_id, n_lines, score, flagged, "
                        "closed_log_ts, decision_ms) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (block_id) DO UPDATE "
                        "SET last_line_id = EXCLUDED.last_line_id, n_lines = EXCLUDED.n_lines, score = EXCLUDED.score, "
                        "flagged = EXCLUDED.flagged, closed_log_ts = EXCLUDED.closed_log_ts, closed_at = now()",
                        pending,
                    )
                pending.clear()
            conn.execute(
                "UPDATE stream_status SET lines_read = %s, last_line_id = %s, sessions_closed = %s, "
                "sessions_flagged = %s, rate_actual = %s, mean_decision_ms = %s, current_log_ts = %s, "
                "updated_at = now() WHERE id = 1",
                (stats.lines, last_line_id, stats.closed, stats.flagged, stats.rate, stats.mean_decision_ms,
                 current_ts),
            )
            conn.commit()
            metrics.emit({"LinesPerSecond": stats.rate, "SessionsFlagged": stats.flagged,
                          "DecisionMs": stats.mean_decision_ms}, {"Service": "worker"})

        try:
            for line_id, raw in replay(iter_raw_lines(settings.log_source, start=start, limit=limit), rate):
                line = parse_line(line_id, raw)
                template_id = miner.match(line.content)
                current_ts = line.ts
                last_line_id = line_id
                sess = open_sessions.get(line.block_id)
                if sess is None:
                    sess = history.get(line.block_id)
                    if sess is None:
                        sess = history[line.block_id] = OpenSession(line_id, line_id, line.ts)
                    open_sessions[line.block_id] = sess
                sess.last_line_id, sess.last_ts = line_id, line.ts
                sess.templates.append(template_id)
                stats.lines += 1
                if stats.lines % flush_every == 0:
                    cutoff = current_ts - idle
                    quiet = [b for b, s in open_sessions.items() if s.last_ts < cutoff]
                    close_many([(b, open_sessions.pop(b)) for b in quiet])
                    flush()
        finally:
            close_many(list(open_sessions.items()))
            open_sessions.clear()
            flush()
            conn.execute("UPDATE stream_status SET running = false, updated_at = now() WHERE id = 1")
            conn.commit()
    log.info("replayed %s lines at %.0f lines/s, %s sessions closed, %s flagged, mean decision %.3f ms",
             f"{stats.lines:,}", stats.rate, f"{stats.closed:,}", f"{stats.flagged:,}", stats.mean_decision_ms)
    return stats
