"""Write human-readable result files into results/."""

from __future__ import annotations

from pathlib import Path

from logproof.config import get_settings
from logproof.db import connect


def _results_dir() -> Path:
    path = get_settings().results_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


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
