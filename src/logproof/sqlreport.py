"""Run sql/queries.sql and make the 200-line hand-check sheet."""

from __future__ import annotations

import csv
import random
import re
from decimal import Decimal
from pathlib import Path

from logproof.config import PROJECT_DIR, get_settings
from logproof.db import connect
from logproof.evaluate import refuse_to_overwrite_filled
from logproof.templates import load_loghub_templates, match_loghub

QUERY_FILE = PROJECT_DIR / "sql" / "queries.sql"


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
    settings = get_settings()
    out = ["# SQL query results", "", "Produced by `logproof queries` from `sql/queries.sql`.", ""]
    with connect() as conn:
        for name, desc, sql in parse_queries(QUERY_FILE.read_text()):
            cur = conn.execute(sql)
            cols = [c.name for c in cur.description]
            rows = cur.fetchall()
            out += [f"## {name}", "", desc, "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
            out += ["| " + " | ".join(_fmt(v) for v in row) + " |" for row in rows]
            out.append("")
    settings.results_dir.mkdir(parents=True, exist_ok=True)
    path = settings.results_dir / "sql_queries.md"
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
    path = settings.results_dir / "handcheck_200_lines.csv"
    refuse_to_overwrite_filled(path, "hand_ok")
    settings.results_dir.mkdir(parents=True, exist_ok=True)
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
