"""Result files in results/: ingest report, SQL query output, hand-check sheet, streaming replay."""

from __future__ import annotations

import csv
import random
import re
from decimal import Decimal
from pathlib import Path

from logproof.config import PROJECT_DIR, get_settings
from logproof.db import connect
from logproof.templates import load_loghub_templates, match_loghub

QUERY_FILE = PROJECT_DIR / "sql" / "queries.sql"


def _results_dir() -> Path:
    path = get_settings().results_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def refuse_to_overwrite_filled(path: Path, column: str) -> None:
    """Stop before a sheet that someone has filled in is replaced by a blank one."""
    if path.exists():
        with path.open(newline="") as handle:
            if any((row.get(column) or "").strip() for row in csv.DictReader(handle)):
                raise FileExistsError(f"{path} is already filled in; move it away first to make a new sheet")


# ---------------------------------------------------------------------------
# Ingest (FR1 to FR4)


def write_ingest_report(report) -> Path:
    settings = get_settings()
    with connect() as conn:
        templates = conn.execute(
            "SELECT template_id, n_lines, loghub_event, template FROM templates ORDER BY template_id"
        ).fetchall()
        label_counts = dict(conn.execute("SELECT label, count(*) FROM labels GROUP BY label").fetchall())

    lines = [
        "# Ingest report",
        "",
        "Produced by `logproof ingest`. Numbers come straight from Postgres.",
        "",
        "| Check | Value |",
        "|---|---|",
        f"| Lines loaded | {report.lines:,} |",
        f"| Drain3 templates | {report.templates} |",
        f"| Label rows (anomaly_label.csv) | {report.labels:,} |",
        f"| Label file: Normal / Anomaly | {label_counts.get('Normal', 0):,} / {label_counts.get('Anomaly', 0):,} |",
        f"| Sessions built | {report.sessions:,} |",
        f"| Sessions: Normal / Anomaly | {report.normal:,} / {report.anomaly:,} |",
        f"| Blocks in the log with no label | {report.blocks_without_label:,} |",
        f"| Labels with no lines in the log | {report.labels_without_lines:,} |",
        f"| Time taken | {report.seconds:.0f} s |",
        "",
        "## Templates and the Loghub cross-check",
        "",
        "Each Drain3 template was compared with Loghub's 29 hand-made templates on up to "
        "50 sample lines. `Loghub match` shows which Loghub event those lines fall under.",
        "",
        "| ID | Lines | Loghub match | Drain3 template |",
        "|---|---|---|---|",
    ]
    for template_id, n_lines, event, template in templates:
        hits = report.template_to_loghub.get(template_id, {})
        detail = ", ".join(f"{k} x{v}" for k, v in sorted(hits.items())) if len(hits) > 1 else (event or "none")
        safe = template.replace("|", "\\|")
        lines.append(f"| {template_id} | {n_lines:,} | {detail} | `{safe}` |")
    covered = sorted({e for _, _, e, _ in templates if e and e != "none"}, key=lambda e: int(e[1:]))
    lines += [
        "",
        f"Loghub events covered by at least one Drain3 template: {len(covered)} of 29.",
        "",
        f"Data folder: `{settings.data_dir.name}`",
    ]
    path = _results_dir() / "ingest_report.md"
    path.write_text("\n".join(lines) + "\n")
    return path


# ---------------------------------------------------------------------------
# SQL queries (FR3) and the 200-line hand-check sheet (FR2)


def parse_queries(text: str) -> list[tuple[str, str, str]]:
    """Split queries.sql into (name, description, sql) using the '-- name:' markers."""
    blocks = re.split(r"^-- name: ", text, flags=re.MULTILINE)[1:]
    out = []
    for block in blocks:
        lines = block.splitlines()
        name = lines[0].strip()
        desc = []
        body_start = 1
        for i, line in enumerate(lines[1:], start=1):
            if line.startswith("--"):
                desc.append(line[2:].strip())
            else:
                body_start = i
                break
        sql = "\n".join(lines[body_start:]).strip().rstrip(";")
        out.append((name, " ".join(desc), sql))
    return out


def _fmt(value) -> str:
    if isinstance(value, float | Decimal):
        return f"{value:,.4g}" if abs(value) < 1000 else f"{value:,.0f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value).replace("|", "\\|")


def run_queries() -> Path:
    out = ["# SQL query results", "", "Produced by `logproof queries` from `sql/queries.sql`.", ""]
    with connect() as conn:
        for name, desc, sql in parse_queries(QUERY_FILE.read_text()):
            cur = conn.execute(sql)
            cols = [c.name for c in cur.description]
            rows = cur.fetchall()
            out += [f"## {name}", "", desc, "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
            out += ["| " + " | ".join(_fmt(v) for v in row) + " |" for row in rows]
            out.append("")
    path = _results_dir() / "sql_queries.md"
    path.write_text("\n".join(out))
    return path


def write_handcheck_sheet(n: int = 200) -> Path:
    """Pick N random lines (fixed seed) and list each with its Drain3 template.

    The `hand_ok` column is left empty for a person to fill in. The
    `loghub_agrees` column is an automatic second opinion: whether the line also
    matches the Loghub template that this Drain3 template maps to.
    """
    settings = get_settings()
    rng = random.Random(settings.seed)
    patterns = load_loghub_templates(settings.loghub_templates_path)
    with connect() as conn:
        total = conn.execute("SELECT count(*) FROM lines").fetchone()[0]
        ids = sorted(rng.sample(range(1, total + 1), n))
        rows = conn.execute(
            "SELECT l.line_id, l.content, t.template_id, t.template, t.loghub_event "
            "FROM lines l JOIN templates t USING (template_id) WHERE l.line_id = ANY(%s) ORDER BY l.line_id",
            (ids,),
        ).fetchall()
    path = _results_dir() / "handcheck_200_lines.csv"
    refuse_to_overwrite_filled(path, "hand_ok")
    agree = 0
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["line_id", "content", "template_id", "drain3_template", "loghub_event",
                         "loghub_agrees", "hand_ok", "note"])
        for line_id, content, template_id, template, event in rows:
            ok = match_loghub(content, patterns) == event
            agree += ok
            writer.writerow([line_id, content, template_id, template, event, "yes" if ok else "no", "", ""])
    print(f"{agree}/{len(rows)} sampled lines agree with the Loghub template mapping")
    return path


# ---------------------------------------------------------------------------
# Streaming replay (NFR11)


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
    path = _results_dir() / "streaming.md"
    path.write_text("\n".join(lines) + "\n")
    return path
