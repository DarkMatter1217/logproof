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
FLUSH_EVERY = 2000  # lines between database writes

SAVE_SESSIONS_SQL = """
INSERT INTO stream_sessions (block_id, first_line_id, last_line_id, n_lines, score, flagged, closed_log_ts, decision_ms)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (block_id) DO UPDATE
SET last_line_id = EXCLUDED.last_line_id, n_lines = EXCLUDED.n_lines, score = EXCLUDED.score,
    flagged = EXCLUDED.flagged, closed_log_ts = EXCLUDED.closed_log_ts, closed_at = now()
"""
SAVE_STATUS_SQL = """
UPDATE stream_status
SET lines_read = %s, last_line_id = %s, sessions_closed = %s, sessions_flagged = %s,
    rate_actual = %s, mean_decision_ms = %s, current_log_ts = %s, updated_at = now()
WHERE id = 1
"""


@dataclass
class Session:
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
    last_line_id: int | None = None
    last_ts: datetime | None = None
    started: float = field(default_factory=time.monotonic)

    @property
    def rate(self) -> float:
        return self.lines / max(time.monotonic() - self.started, 1e-9)

    @property
    def mean_decision_ms(self) -> float:
        return self.decision_ms_total / self.closed if self.closed else 0.0


def run_worker(rate: float = 500.0, start: int = 1, limit: int | None = None,
               idle_seconds: float = 120.0) -> WorkerStats:
    settings = get_settings()
    miner = load_miner(ensure_local(settings.drain_state_path))
    detector = load_detector()
    stats = WorkerStats()
    idle = timedelta(seconds=idle_seconds)
    history: dict[str, Session] = {}  # every block seen so far, with all its lines
    waiting: dict[str, Session] = {}  # the blocks in `history` that have lines not scored yet
    flagged_blocks: set[str] = set()

    def score_and_save(blocks: list[str]) -> None:
        """Score these blocks in one model call, then write them and the worker's progress to the database."""
        sessions = [waiting.pop(b) for b in blocks]
        started = time.perf_counter()
        results = detector.score_many([s.templates for s in sessions])
        ms_each = (time.perf_counter() - started) * 1000 / max(len(blocks), 1)
        rows = []
        for block_id, s, (score, flagged) in zip(blocks, sessions, results, strict=True):
            if flagged:
                flagged_blocks.add(block_id)
            else:
                flagged_blocks.discard(block_id)
            rows.append((block_id, s.first_line_id, s.last_line_id, len(s.templates), score, flagged, s.last_ts, ms_each))
        stats.closed += len(rows)
        stats.flagged = len(flagged_blocks)
        stats.decision_ms_total += ms_each * len(rows)
        with conn.cursor() as cur:
            cur.executemany(SAVE_SESSIONS_SQL, rows)
        conn.execute(SAVE_STATUS_SQL, (stats.lines, stats.last_line_id, stats.closed, stats.flagged, stats.rate,
                                       stats.mean_decision_ms, stats.last_ts))
        conn.commit()
        metrics.emit({"LinesPerSecond": stats.rate, "SessionsFlagged": stats.flagged,
                      "DecisionMs": stats.mean_decision_ms}, {"Service": "worker"})

    with connect() as conn:
        conn.execute("TRUNCATE stream_sessions, stream_status")
        conn.execute("INSERT INTO stream_status (id, running, rate_target) VALUES (1, true, %s)", (rate,))
        conn.commit()
        try:
            for line_id, raw in replay(iter_raw_lines(settings.log_source, start=start, limit=limit), rate):
                line = parse_line(line_id, raw)
                session = history.get(line.block_id)
                if session is None:
                    session = history[line.block_id] = Session(line_id, line_id, line.ts)
                waiting[line.block_id] = session
                session.last_line_id, session.last_ts = line_id, line.ts
                session.templates.append(miner.match(line.content))
                stats.lines += 1
                stats.last_line_id, stats.last_ts = line_id, line.ts
                if stats.lines % FLUSH_EVERY == 0:
                    score_and_save([b for b, s in waiting.items() if s.last_ts < line.ts - idle])
        finally:
            score_and_save(list(waiting))
            conn.execute("UPDATE stream_status SET running = false, updated_at = now() WHERE id = 1")
            conn.commit()
    log.info("replayed %s lines at %.0f lines/s, %s sessions closed, %s flagged, mean decision %.3f ms",
             f"{stats.lines:,}", stats.rate, f"{stats.closed:,}", f"{stats.flagged:,}", stats.mean_decision_ms)
    return stats
