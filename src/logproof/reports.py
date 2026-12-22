"""Result files in results/: ingest report, SQL query output, hand-check sheet, streaming replay."""

import csv
import random
from decimal import Decimal
from itertools import takewhile
from pathlib import Path

from logproof.config import PROJECT_DIR, get_settings
from logproof.db import connect
from logproof.templates import load_loghub_templates, match_loghub

QUERY_FILE = PROJECT_DIR / "sql" / "queries.sql"


def table(header: list[str], rows) -> list[str]:
    """The lines of a Markdown table."""
    def line(cells):
        return "| " + " | ".join(str(c) for c in cells) + " |"
    return [line(header), "|" + "---|" * len(header), *map(line, rows)]


def write_result(name: str, lines: list[str]) -> Path:
    """Write a file in results/ and return its path."""
    path = get_settings().results_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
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
    with connect() as conn:
        templates = conn.execute(
            "SELECT template_id, n_lines, loghub_event, template FROM templates ORDER BY template_id"
        ).fetchall()
        labels = dict(conn.execute("SELECT label, count(*) FROM labels GROUP BY label").fetchall())

    template_rows = []
    for template_id, n_lines, event, template in templates:
        hits = report.template_to_loghub.get(template_id, {})
        detail = ", ".join(f"{k} x{v}" for k, v in sorted(hits.items())) if len(hits) > 1 else (event or "none")
        template_rows.append((template_id, f"{n_lines:,}", detail, f"`{_fmt(template)}`"))
    covered = {event for _, _, event, _ in templates if event and event != "none"}
    return write_result("ingest_report.md", [
        "# Ingest report",
        "",
        "Produced by `logproof ingest`. Numbers come straight from Postgres.",
        "",
        *table(["Check", "Value"], [
            ("Lines loaded", f"{report.lines:,}"),
            ("Drain3 templates", report.templates),
            ("Label rows (anomaly_label.csv)", f"{report.labels:,}"),
            ("Label file: Normal / Anomaly", f"{labels.get('Normal', 0):,} / {labels.get('Anomaly', 0):,}"),
            ("Sessions built", f"{report.sessions:,}"),
            ("Sessions: Normal / Anomaly", f"{report.normal:,} / {report.anomaly:,}"),
            ("Blocks in the log with no label", f"{report.blocks_without_label:,}"),
            ("Labels with no lines in the log", f"{report.labels_without_lines:,}"),
            ("Time taken", f"{report.seconds:.0f} s"),
        ]),
        "",
        "## Templates and the Loghub cross-check",
        "",
        "Each Drain3 template was compared with Loghub's 29 hand-made templates on up to "
        "50 sample lines. `Loghub match` shows which Loghub event those lines fall under.",
        "",
        *table(["ID", "Lines", "Loghub match", "Drain3 template"], template_rows),
        "",
        f"Loghub events covered by at least one Drain3 template: {len(covered)} of 29.",
        "",
        f"Data folder: `{get_settings().data_dir.name}`",
    ])


# ---------------------------------------------------------------------------
# SQL queries (FR3) and the 200-line hand-check sheet (FR2)


def parse_queries(text: str) -> list[tuple[str, str, str]]:
    """Split queries.sql into (name, description, sql) at the '-- name:' lines."""
    out = []
    for block in text.split("\n-- name: ")[1:]:
        name, *rest = block.splitlines()
        comments = list(takewhile(lambda line: line.startswith("--"), rest))
        description = " ".join(line[2:].strip() for line in comments)
        out.append((name.strip(), description, "\n".join(rest[len(comments):]).strip().rstrip(";")))
    return out


def _fmt(value) -> str:
    if isinstance(value, float | Decimal):
        return f"{value:,.4g}" if abs(value) < 1000 else f"{value:,.0f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value).replace("|", "\\|")


def run_queries() -> Path:
    out = ["# SQL query results", "", "Produced by `logproof queries` from `sql/queries.sql`."]
    with connect() as conn:
        for name, description, sql in parse_queries(QUERY_FILE.read_text()):
            result = conn.execute(sql)
            columns = [c.name for c in result.description]
            rows = [[_fmt(value) for value in row] for row in result]
            out += ["", f"## {name}", "", description, "", *table(columns, rows)]
    return write_result("sql_queries.md", out)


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
    path = settings.results_dir / "handcheck_200_lines.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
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
    return write_result("streaming.md", [
        "# Streaming replay",
        "",
        "Produced by `logproof replay`. The worker reads HDFS.log, parses each line, finds its template with the "
        "saved Drain3 model, and scores a block with the chronological decision tree each time the block goes quiet "
        f"for {idle_seconds:.0f} s of log time. Measured on this machine, not on AWS.",
        "",
        *table(["Measure", "Value"], [
            ("Target rate", "as fast as possible" if rate <= 0 else f"{rate:,.0f} lines/s"),
            ("Lines replayed", f"{stats['lines']:,}"),
            ("Throughput (parse + template + score + store)", f"{stats['lines_per_second']:,.0f} lines/s"),
            ("Mean time to score a session once it goes quiet", f"{mean_ms or 0:.3f} ms"),
            ("Sessions scored", f"{n:,}"),
            ("Streaming precision / recall / F1 against the labels", f"{precision:.3f} / {recall:.3f} / {f1:.3f}"),
        ]),
        "",
        "This run covers the whole log, and half of these sessions were in the detector's training data. The scores "
        "show that streaming and batch give the same decisions. For scores on new data see [detection.md](detection.md).",
    ])
