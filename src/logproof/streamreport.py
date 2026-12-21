"""Streaming results: how the replay worker's decisions compare with the labels (NFR11)."""

from __future__ import annotations

from pathlib import Path

from logproof.config import get_settings
from logproof.db import connect


def write_stream_report(stats: dict, idle_seconds: float, rate: float) -> Path:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT count(*),
                   count(*) FILTER (WHERE ss.flagged AND s.is_anomaly),
                   count(*) FILTER (WHERE ss.flagged AND NOT s.is_anomaly),
                   count(*) FILTER (WHERE NOT ss.flagged AND s.is_anomaly),
                   avg(ss.decision_ms)
            FROM stream_sessions ss JOIN sessions s USING (block_id)
            """
        ).fetchone()
    n, tp, fp, fn, mean_ms = row
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    settings = get_settings()
    lines = [
        "# Streaming replay",
        "",
        "Produced by `logproof replay`. The worker reads HDFS.log, parses each line, finds its template with the "
        "saved Drain3 model, and scores a block with the chronological decision tree each time the block goes quiet "
        f"for {idle_seconds:.0f} s of log time. Measured on this machine, not on AWS.",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Target rate | {'as fast as possible' if rate <= 0 else f'{rate:,.0f} lines/s'} |",
        f"| Lines replayed | {stats['lines']:,} |",
        f"| Throughput (parse + template + score + store) | {stats['lines_per_second']:,.0f} lines/s |",
        f"| Mean time to score a session once it goes quiet | {mean_ms or 0:.3f} ms |",
        f"| Sessions scored | {n:,} |",
        f"| Streaming precision / recall / F1 against the labels | {precision:.3f} / {recall:.3f} / {f1:.3f} |",
        "",
        "Streaming scores use the whole log, so most sessions were also in the detector's training half. "
        "They show that the streaming path gives the same decisions as the batch path, not how well the model generalises "
        "(see detection.md for that).",
    ]
    path = settings.results_dir / "streaming.md"
    path.write_text("\n".join(lines) + "\n")
    return path
