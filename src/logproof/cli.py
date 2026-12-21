"""Command line entry point: `uv run logproof --help`."""

from __future__ import annotations

import json
import logging

import typer

app = typer.Typer(add_completion=False, help="LogProof: grounded root-cause explanations for HDFS logs.")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for noisy in ("httpx", "drain3", "botocore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    _setup_logging(verbose)


@app.command()
def ingest(limit: int = typer.Option(None, help="Only load the first N lines (for quick tests).")) -> None:
    """Parse HDFS.log, mine templates, load Postgres and build sessions (FR1 to FR4)."""
    from logproof.ingest import run_ingest
    from logproof.reports import write_ingest_report

    report = run_ingest(limit=limit)
    path = write_ingest_report(report)
    typer.echo(json.dumps({k: v for k, v in report.__dict__.items() if k != "template_to_loghub"}, indent=2))
    typer.echo(f"report written to {path}")


@app.command()
def queries() -> None:
    """Run the documented SQL queries in sql/queries.sql and save their output (FR3)."""
    from logproof.sqlreport import run_queries

    typer.echo(f"written to {run_queries()}")


@app.command()
def handcheck(n: int = 200) -> None:
    """Make the sheet for hand-checking N random lines against their templates (FR2)."""
    from logproof.sqlreport import write_handcheck_sheet

    typer.echo(f"written to {write_handcheck_sheet(n)}")


@app.command()
def train(
    train_ratio: float = typer.Option(0.5, help="Share of sessions used for training in both splits."),
    only: list[str] = typer.Option(None, help="Only train these models."),
) -> None:
    """Train the detectors on the chronological and random splits (FR5 to FR7)."""
    from logproof.detect.train import run_training, write_detection_report

    results, split_info = run_training(train_ratio=train_ratio, only=only)
    typer.echo(f"written to {write_detection_report(results, split_info, train_ratio)}")


@app.command()
def evaluate(
    n: int = typer.Option(100, help="Number of failed sessions to explain."),
    detector: str = typer.Option("decision_tree", help="Detector whose caught failures are explained."),
) -> None:
    """Explain N caught failures in all variants and write results/grounding.md (FR10)."""
    from logproof.evaluate import run_evaluation

    m = run_evaluation(n=n, detector=detector)
    typer.echo(json.dumps(m["variants"], indent=2))


@app.command()
def report() -> None:
    """Recompute results/grounding.md from stored explanations and hand labels."""
    from logproof.config import get_settings
    from logproof.evaluate import compute_metrics
    from logproof.explain.llm import make_client

    settings = get_settings()
    blocks = json.loads((settings.results_dir / "eval_sessions.json").read_text())
    client = make_client(settings)
    compute_metrics(client.provider, client.model, blocks)
    typer.echo(f"written to {settings.results_dir / 'grounding.md'}")


@app.command("label-sheet")
def label_sheet(n: int = 50) -> None:
    """Make a blind sheet of N claims for hand labelling (results/hand_labels.csv)."""
    from logproof.evaluate import write_label_sheet

    typer.echo(f"written to {write_label_sheet(n)}")


@app.command("import-labels")
def import_labels(
    path: str = typer.Argument("results/hand_labels.csv"),
    labeled_by: str = typer.Option("unknown", help="Who filled in the sheet. Shown in the report."),
) -> None:
    """Load a filled-in hand label sheet (CSV or the committed JSON) into Postgres."""
    from pathlib import Path

    from logproof.evaluate import import_labels as _import

    typer.echo(f"imported {_import(Path(path), labeled_by)} labels")


@app.command()
def replay(
    rate: float = typer.Option(500.0, help="Lines per second (0 = as fast as possible)."),
    start: int = typer.Option(1, help="First line ID to replay."),
    limit: int = typer.Option(None, help="Stop after this many lines."),
    idle_seconds: float = typer.Option(120.0, help="Close a session after this much log time without new lines."),
) -> None:
    """Replay HDFS.log as a stream, score sessions as they finish (FR1, NFR11)."""
    from logproof.worker import run_worker

    stats = run_worker(rate=rate, start=start, limit=limit, idle_seconds=idle_seconds)
    out = {"lines": stats.lines, "lines_per_second": round(stats.rate, 1),
           "sessions_closed": stats.closed, "sessions_flagged": stats.flagged,
           "mean_decision_ms": round(stats.mean_decision_ms, 4)}
    typer.echo(json.dumps(out, indent=2))
    if start == 1 and limit is None:
        from logproof.streamreport import write_stream_report

        typer.echo(f"written to {write_stream_report(out, idle_seconds, rate)}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the API and demo page."""
    import uvicorn

    uvicorn.run("logproof.api.app:app", host=host, port=port)


if __name__ == "__main__":
    app()
