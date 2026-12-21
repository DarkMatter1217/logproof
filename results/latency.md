# API latency

`scripts/benchmark_api.py` against http://localhost:8000 on Darwin arm64. One client, one request at a time.

| POST /analyze | Requests | p50 | p95 | p99 | Max |
|---|---|---|---|---|---|
| Detection only | 500 | 3.8 ms | 4.4 ms | 5.3 ms | 15.6 ms |
| With explanation, model answers cached | 100 | 13.2 ms | 16.5 ms | 26.0 ms | 35.6 ms |

The second row does not include the model. The time of a fresh model answer is in [grounding.md](grounding.md).
