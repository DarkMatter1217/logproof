"""Milestone 1 pipeline: parse every line, mine templates, store, sessionize.

    raw HDFS.log -> parse header -> Drain3 template -> COPY into lines
    anomaly_label.csv -> labels
    lines + labels -> sessions (one row per block)
"""

import csv
import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import psycopg

from logproof.config import Settings, get_settings
from logproof.db import apply_schema, connect
from logproof.hdfs import parse_line
from logproof.replay import iter_raw_lines
from logproof.templates import TemplateMinerCache, load_loghub_templates, match_loghub

log = logging.getLogger(__name__)

SAMPLES_PER_TEMPLATE = 50


@dataclass
class IngestReport:
    lines: int = 0
    templates: int = 0
    labels: int = 0
    sessions: int = 0
    normal: int = 0
    anomaly: int = 0
    blocks_without_label: int = 0
    labels_without_lines: int = 0
    seconds: float = 0.0
    template_to_loghub: dict[int, dict[str, int]] = field(default_factory=dict)


def reset_tables(conn: psycopg.Connection) -> None:
    conn.execute(
        "TRUNCATE hand_labels, claims, explanations, predictions, detector_runs, "
        "splits, sessions, labels, lines, templates RESTART IDENTITY CASCADE"
    )
    conn.commit()


def load_lines(conn: psycopg.Connection, settings: Settings,
               limit: int | None = None) -> tuple[int, TemplateMinerCache, dict]:
    """Stream every line into Postgres and train Drain3 on the way."""
    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    settings.drain_state_path.unlink(missing_ok=True)
    miner = TemplateMinerCache(settings.drain_state_path)
    samples: dict[int, list[str]] = defaultdict(list)

    conn.execute("DROP INDEX IF EXISTS lines_block_idx")
    count = 0
    started = time.monotonic()
    copy_sql = "COPY lines (line_id, ts, pid, level, component, content, block_id, template_id) FROM STDIN"
    with conn.cursor() as cur, cur.copy(copy_sql) as copy:
        for line_id, raw in iter_raw_lines(settings.log_source, limit=limit):
            line = parse_line(line_id, raw)
            template_id = miner.add(line.content)
            if len(samples[template_id]) < SAMPLES_PER_TEMPLATE:
                samples[template_id].append(line.content)
            copy.write_row((line.line_id, line.ts, line.pid, line.level, line.component,
                            line.content, line.block_id, template_id))
            count += 1
            if count % 1_000_000 == 0:
                rate = count / (time.monotonic() - started)
                log.info("loaded %s lines (%.0f lines/s)", f"{count:,}", rate)
    log.info("building index on lines(block_id, line_id)")
    conn.execute("CREATE INDEX lines_block_idx ON lines (block_id, line_id)")
    conn.commit()
    miner.save()
    return count, miner, samples


def load_templates(conn: psycopg.Connection, settings: Settings, miner: TemplateMinerCache,
                   samples: dict[int, list[str]]) -> dict[int, dict[str, int]]:
    """Store Drain3 templates and cross-check them against Loghub's 29."""
    patterns = load_loghub_templates(settings.loghub_templates_path)
    mapping: dict[int, dict[str, int]] = {}
    rows = []
    for template_id, template in sorted(miner.templates().items()):
        hits = Counter(match_loghub(c, patterns) or "none" for c in samples.get(template_id, []))
        mapping[template_id] = dict(hits)
        best = hits.most_common(1)[0][0] if hits else None
        rows.append((template_id, template, miner.counts[template_id], best))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO templates (template_id, template, n_lines, loghub_event) VALUES (%s, %s, %s, %s)",
            rows,
        )
    conn.commit()
    return mapping


def load_labels(conn: psycopg.Connection, settings: Settings) -> int:
    copy_sql = "COPY labels (block_id, label) FROM STDIN"
    with settings.label_path.open(newline="") as handle, conn.cursor() as cur:
        with cur.copy(copy_sql) as copy:
            for row in csv.DictReader(handle):
                copy.write_row((row["BlockId"], row["Label"]))
        count = cur.rowcount
    conn.commit()
    return count


BUILD_SESSIONS_SQL = """
INSERT INTO sessions (block_id, first_line_id, last_line_id, first_ts, last_ts,
                      n_lines, is_anomaly, event_seq)
SELECT l.block_id,
       min(l.line_id),
       max(l.line_id),
       min(l.ts),
       max(l.ts),
       count(*),
       bool_or(lb.label = 'Anomaly'),
       array_agg(l.template_id ORDER BY l.line_id)
FROM lines AS l
JOIN labels AS lb USING (block_id)
GROUP BY l.block_id
"""


def build_sessions(conn: psycopg.Connection, report: IngestReport) -> None:
    conn.execute("SET LOCAL work_mem = '512MB'")
    conn.execute(BUILD_SESSIONS_SQL)
    report.sessions, report.normal, report.anomaly = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE NOT is_anomaly), count(*) FILTER (WHERE is_anomaly) FROM sessions"
    ).fetchone()
    # EXCEPT keeps the block IDs that are only in the first table
    report.blocks_without_label, report.labels_without_lines = conn.execute(
        "SELECT (SELECT count(*) FROM (SELECT block_id FROM lines EXCEPT SELECT block_id FROM labels) AS a), "
        "(SELECT count(*) FROM (SELECT block_id FROM labels EXCEPT SELECT block_id FROM sessions) AS b)"
    ).fetchone()
    conn.execute("ANALYZE sessions")
    conn.commit()


def run_ingest(limit: int | None = None) -> IngestReport:
    settings = get_settings()
    report = IngestReport()
    started = time.monotonic()
    with connect() as conn:
        apply_schema(conn)
        reset_tables(conn)
        log.info("loading lines from %s", settings.log_source)
        report.lines, miner, samples = load_lines(conn, settings, limit)
        report.template_to_loghub = load_templates(conn, settings, miner, samples)
        report.templates = len(report.template_to_loghub)
        report.labels = load_labels(conn, settings)
        log.info("building sessions")
        build_sessions(conn, report)
        conn.execute("ANALYZE lines")
        conn.commit()
    report.seconds = time.monotonic() - started
    return report
