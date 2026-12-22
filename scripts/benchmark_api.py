"""Measure POST /analyze latency on a running API and write results/latency.md (FR11).

    uv run python scripts/benchmark_api.py [--url http://localhost:8000] [--n 500]

One client, one request at a time, over HTTP. Two cases:
  detection only      random sessions from the chronological test split
  cached explanation  the evaluation sessions, whose LLM answers are already in
                      the cache, so this times the API, database and checker but
                      not the model
The time of a fresh model answer is in results/grounding.md (LLM time per explanation).
"""

import argparse
import json
import platform
import random
import time

import httpx
import numpy as np

from logproof.config import get_settings
from logproof.db import connect_reader
from logproof.reports import table, write_result


def measure(client: httpx.Client, bodies: list[dict]) -> dict:
    client.post("/analyze", json=bodies[0]).raise_for_status()  # load the detector before timing
    times = []
    for body in bodies:
        started = time.perf_counter()
        client.post("/analyze", json=body).raise_for_status()
        times.append((time.perf_counter() - started) * 1000)
    p50, p95, p99 = np.percentile(times, [50, 95, 99])
    return {"requests": len(times), "p50_ms": p50, "p95_ms": p95, "p99_ms": p99, "max_ms": max(times)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--n", type=int, default=500)
    args = parser.parse_args()
    settings = get_settings()

    with connect_reader() as conn:
        test_blocks = [r[0] for r in conn.execute(
            "SELECT block_id FROM splits WHERE split_name = 'chronological' AND part = 'test' ORDER BY block_id")]
    sample = random.Random(settings.seed).sample(test_blocks, args.n)
    cases = {"Detection only": [{"block_id": b, "explain": "never"} for b in sample]}
    eval_path = settings.results_dir / "eval_sessions.json"
    if eval_path.exists():
        cases["With explanation, model answers cached"] = [
            {"block_id": b, "explain": "always"} for b in json.loads(eval_path.read_text())]

    with httpx.Client(base_url=args.url, timeout=settings.llm_timeout_s) as client:
        results = {name: measure(client, bodies) for name, bodies in cases.items()}

    machine = f"{platform.system()} {platform.machine()}"
    rows = [(name, r["requests"], *(f"{r[key]:.1f} ms" for key in ("p50_ms", "p95_ms", "p99_ms", "max_ms")))
            for name, r in results.items()]
    write_result("latency.json", [json.dumps({"url": args.url, "machine": machine, **results}, indent=2)])
    path = write_result("latency.md", [
        "# API latency",
        "",
        f"`scripts/benchmark_api.py` against {args.url} on {machine}. One client, one request at a time.",
        "",
        *table(["POST /analyze", "Requests", "p50", "p95", "p99", "Max"], rows),
        "",
        "The second row does not include the model. The time of a fresh model answer is in [grounding.md](grounding.md).",
    ])
    print(path.read_text())


if __name__ == "__main__":
    main()
