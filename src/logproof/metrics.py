"""Metrics in CloudWatch Embedded Metric Format (EMF), plus an in-memory
summary for local runs.

On AWS, a JSON line printed to stdout in EMF is turned into CloudWatch metrics
by the log agent, with no extra API calls (and no extra cost per call).
Locally the same lines just appear in the logs.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import deque

NAMESPACE = "LogProof"
_lock = threading.Lock()
_latencies: deque[float] = deque(maxlen=5000)
_counters: dict[str, float] = {"requests": 0, "errors": 0, "llm_input_tokens": 0, "llm_output_tokens": 0,
                               "claims_shown": 0, "claims_unsupported_generated": 0, "claims_generated": 0}


def emit(metrics: dict[str, float], dimensions: dict[str, str] | None = None, units: dict[str, str] | None = None) -> None:
    dims = dimensions or {"Service": "api"}
    payload = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [{
                "Namespace": NAMESPACE,
                "Dimensions": [list(dims)],
                "Metrics": [{"Name": k, "Unit": (units or {}).get(k, "None")} for k in metrics],
            }],
        },
        **dims,
        **metrics,
    }
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def record_request(path: str, latency_ms: float, error: bool) -> None:
    with _lock:
        _latencies.append(latency_ms)
        _counters["requests"] += 1
        _counters["errors"] += int(error)
    emit({"Latency": latency_ms, "Errors": int(error)}, {"Service": "api", "Route": path},
         {"Latency": "Milliseconds", "Errors": "Count"})


def record_explanation(input_tokens: int, output_tokens: int, generated: int, unsupported: int) -> None:
    with _lock:
        _counters["llm_input_tokens"] += input_tokens
        _counters["llm_output_tokens"] += output_tokens
        _counters["claims_generated"] += generated
        _counters["claims_unsupported_generated"] += unsupported
    rate = unsupported / generated if generated else 0.0
    emit({"LLMInputTokens": input_tokens, "LLMOutputTokens": output_tokens, "UnsupportedClaimRate": rate},
         units={"LLMInputTokens": "Count", "LLMOutputTokens": "Count", "UnsupportedClaimRate": "None"})


def summary() -> dict:
    with _lock:
        lat = sorted(_latencies)
        counters = dict(_counters)

    def pct(p: float):
        return None if not lat else lat[min(len(lat) - 1, int(round(p * (len(lat) - 1))))]

    gen = counters["claims_generated"]
    return {
        **counters,
        "latency_ms": {"p50": pct(0.5), "p95": pct(0.95), "max": lat[-1] if lat else None, "n": len(lat)},
        "unsupported_claim_rate": counters["claims_unsupported_generated"] / gen if gen else None,
    }
