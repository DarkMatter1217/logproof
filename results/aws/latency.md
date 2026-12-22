# API latency on AWS

Measured on December 21, 2026 with `scripts/benchmark_api.py`, one request at a time. The API ran on ECS Fargate (1 vCPU, 2 GB, ARM) in `us-west-2`, with the database on RDS (`db.t4g.micro`, Postgres 17). The explanations came from the model answer cache, so the time the model needs is not included.

## Measured by the app itself

The app logs how long it took to answer each request, so these numbers leave out the network between the client and AWS.

| POST /analyze | Requests | p50 | p95 | p99 | Max |
|---|---|---|---|---|---|
| Detection only | 500 | 53.6 ms | 62.4 ms | 135.0 ms | 222.0 ms |
| With explanation, model answers cached | 100 | 149.9 ms | 173.8 ms | 233.6 ms | 314.0 ms |

## Measured from a laptop over the internet

| POST /analyze | Requests | p50 | p95 | p99 | Max |
|---|---|---|---|---|---|
| Detection only | 500 | 138.6 ms | 191.2 ms | 246.3 ms | 353.9 ms |
| With explanation, model answers cached | 100 | 235.1 ms | 301.4 ms | 342.2 ms | 399.6 ms |

About 85 ms of each request here is the trip between the laptop and Oregon.

On the laptop with the local database, the same requests took 3.8 ms and 13.2 ms ([latency.md](../latency.md)). The AWS setup is the smallest one on offer. It is probably slower because the database has 1 GB of memory for 3.85 GB of data, and because every query crosses the network between the app and the database. I did not measure this further.
