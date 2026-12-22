# LogProof

[![CI](https://github.com/DarkMatter1217/logproof/actions/workflows/ci.yml/badge.svg)](https://github.com/DarkMatter1217/logproof/actions/workflows/ci.yml)

LogProof explains why a file block failed in a Hadoop (HDFS) log, and shows the log lines behind every sentence of the explanation.

The whole pipeline runs on a laptop with Docker, Postgres and a local LLM (through Ollama). I also ran the grounding test on Amazon Bedrock, and the app on AWS for a short test on December 21, 2026 ([results and screenshots](#running-on-aws)). I deleted the AWS resources after the test, so nothing is running there now. The steps to build it again are in [aws/README.md](aws/README.md).

## Summary

LogProof reads a log, groups the lines into sessions (one per HDFS block) and flags the sessions that look like failures. An LLM then explains each flagged session in a few sentences, and every sentence has to cite the lines it is based on. A rule-based checker reads those lines and hides any sentence they do not support.

To see if the checker helps, I ran it on 100 failed sessions. An explanation from a plain LLM had about 1.9 unsupported claims. With citations and the checker, about 0.5 were left. The checker still makes mistakes: I labelled 25 of the claims it accepted, and 18 of them were really supported ([details below](#grounding-o3-o4)).

![The demo page: a flagged session, four supported claims with the lines they cite, and one rejected guess about disk failure](docs/demo.png)

## Problem

When a system fails, someone on call has to find the cause in millions of log lines. Older anomaly detectors can mark a session as abnormal, but they do not say why. [Chen et al.](https://ar5iv.labs.arxiv.org/html/2107.05908) write that admins need results they can understand before they trust an automated analysis and act on it.

An LLM can write a readable explanation, but parts of it may have nothing to do with the log. A 2026 [survey of 145 papers](https://zeyang919.github.io/paper/LLM4Log_Survey.pdf) still counts this as an open problem. It is also hard to measure. In [a study done in industry](https://odr.chalmers.se/bitstreams/24339a6c-f19b-4d8d-9a01-313811cb72b2/download), using an LLM to grade the output was not reliable enough to replace people.

So I built a tool whose explanations can be checked line by line, and measured how often the log really supports them.

## What is different from existing work

| Existing work | What it gives you | What it leaves out | What LogProof adds |
|---|---|---|---|
| [loglizer](https://github.com/logpai/loglizer) (older detectors on HDFS) | A normal/abnormal label per session | Any reason why; scores on a random split that leaks | An explanation per flagged session, and scores on a chronological split plus on test sessions never seen in training |
| LLM log explainers (for example [Krone-viz](https://arxiv.org/abs/2605.09222)) | A readable explanation | Proof: you cannot tell which sentences the logs back up | Every claim cites line IDs; a checker marks each claim supported, unsupported or unverifiable, and only supported claims are shown |
| LLM-as-a-judge grading | A score for an explanation | Reliability ([a study in industry](https://odr.chalmers.se/bitstreams/24339a6c-f19b-4d8d-9a01-313811cb72b2/download) found it could not replace human judgment) | Deterministic rules you can read, with their precision and recall measured on 50 labelled claims |
| Plain "cite your sources" prompting | Citations | A check that the citations are right | A repair loop: rejected claims go back to the model with the checker's reasons, and the fixed claims are checked again |

HDFS is a very repetitive dataset. In a random split, 99.95% of the test sessions have an event-count vector that is already in the training set, the same figure [this study](https://arxiv.org/pdf/2610.05807) reports. In the chronological split it is 99.75%. For that reason [detection.md](results/detection.md) also has scores for the few test sessions the models had never seen, and those scores are where the models differ.

The checker can also test claims about things that did not happen ("the block was never added to the blockMap", checked against the whole session) and counts ("the block was received on two datanodes").

## How it works

```mermaid
flowchart LR
    A["HDFS.log (11.2M lines)"] --> B["Parser: header + Drain3 templates, line ID = line number"]
    B --> C[("Postgres: lines, templates, sessions, labels")]
    C --> D["Detector: decision tree on event counts (MLflow)"]
    D -->|flagged session| E["Explainer: LLM writes claims that cite line IDs"]
    C -->|evidence lines, read-only user| F["Checker: 7 rule families"]
    E --> F
    F -->|rejected claims and reasons| G["Repair: one more LLM round"]
    G --> F
    F --> H["FastAPI: /analyze, /sessions/{id}"]
    H --> I["Demo page: cited lines highlighted"]
    R["Replay worker: stream at N lines/s"] --> D
```

### The checker

Each sentence of an explanation is one claim. A claim with citations is checked against the lines it cites. A plain explanation has no citations, so its claims are checked against the whole session, which is easier to pass.

| Rule | What it checks | Example it rejects |
|---|---|---|
| R1 citations | Cited line IDs exist and belong to this session | Citing L999 when the session has no such line |
| R2 entities | Block IDs, node IPs, exception names, log levels, components, line IDs and long numbers in the claim appear in the evidence | "SocketTimeoutException" when the cited line says IOException |
| R3 events | HDFS events the claim describes (deleted, timed out, interrupted, replicated, ...) appear in the evidence. Causes HDFS_v1 never logs (disk failure, memory, CPU load, corruption, race conditions, ...) are rejected | "The write failed because the disk was full" |
| R4 absence | Events the claim says did not happen are missing from the whole session | "The block was never received" when a receiving line exists |
| R5 order | "A before B", "after A, B" match the timestamps and line order | "The exception came before the allocation" when it came after |
| R6 times | Clock times, dates and durations match the evidence | "at 21:00:00" when the line says 20:39:32 |
| R7 counts | "N times", "three exceptions", "two datanodes" match | "three datanodes" when the cited lines name two |

A claim is `supported` if at least one check applied and all of them passed, and `unsupported` if a check failed. It is `unverifiable` if there was nothing to check, for example "this suggests an underlying issue". The checked variants only show supported claims. Every rule has a passing and a failing test in `tests/test_checker.py`.

## Results

Codes such as FR9 or NFR7 are the numbers of the project's own requirements.

I measured everything on a MacBook (24 GB) with the commands in [How to run](#how-to-run), apart from the two sections about AWS. The tables are copied from `results/`.

### Parsing and storage (O1)

All 11,175,629 lines were parsed and stored in about 100 seconds. They form 575,061 sessions (558,223 normal, 16,838 failed), the same numbers as in `anomaly_label.csv`. Every block has a label and every label has lines.

Drain3 found 52 templates. Each one belongs to one of Loghub's 29 hand-made templates, and all 29 are covered. Drain3 has more because it splits some events further, for example by the type of exception. See [ingest_report.md](results/ingest_report.md) and [sql_queries.md](results/sql_queries.md).

### Detection (O2)

Train on 50% of sessions, test on the other 50% (the same ratio loglizer uses for HDFS).

| Model | Random split F1 | Chronological split F1 | Chronological F1 on never-seen sessions | loglizer F1 (published) |
|---|---|---|---|---|
| Logistic regression | 0.970 | 0.890 | 0.850 | 0.933 |
| Decision tree | 0.998 | 0.998 | 0.969 | 0.998 |
| PCA (unsupervised) | 0.771 | 0.149 | 0.638 | |
| Isolation Forest (unsupervised) | 0.661 | 0.658 | 0.731 | |

On the random split my scores are close to loglizer's: the decision tree gets the same 0.998 and logistic regression is a little higher. Training on the first half of the log and testing on the second half is harder. The precision of logistic regression falls from 0.97 to 0.80 and PCA almost stops working, while the decision tree keeps its score.

HDFS looks this easy because 99.75% to 99.95% of the test sessions repeat a pattern from training. On the 710 chronological test sessions that are new, the decision tree still reaches 0.969, so the rest of the pipeline uses it. The full table is in [detection.md](results/detection.md).

### Grounding (O3, O4)

The decision tree caught 100 randomly picked failed sessions from the chronological test split. `qwen3.5:9b` explained each one in four ways. The checker was tuned on 16 sessions from the training half and on made-up test claims, then frozen before this run.

| Variant | Claims shown per explanation | Supported, by the checker | Really supported, corrected with labels | Unsupported claims shown per explanation, corrected | Explanations that still show a claim |
|---|---|---|---|---|---|
| Plain LLM, no citations | 3.48 | 42.5% | 44.4% | 1.93 | 100% |
| Cited, nothing hidden | 3.77 | 46.7% | 46.4% | 2.02 | 100% |
| Cited + checker | 1.76 | 100% | 72.0% | 0.49 | 88% |
| Cited + checker + repair | 2.53 | 100% | 72.0% | 0.71 | 96% |

In the third column the checker grades itself, so the two checked variants get 100% there by design. The "corrected" columns are the ones to look at. For those I labelled 50 claims on a sheet that hides the checker's verdict, and applied the rates I found to all the claims.

Asking for citations did not help by itself: cited explanations have about as many unsupported claims as plain ones. Adding the checker brought them down from 1.93 to 0.49 per explanation, a cut of about three quarters. With only 50 labels, the true cut could be anywhere from about 60% to 86%. The cost is length, since the reader sees about half as many claims.

The repair round gets some of the claims back. It shows 2.53 per explanation instead of 1.76, and still has 63% fewer unsupported ones than the plain LLM.

I wrote the targets down before the run and missed three of the six:

| Target | Measured | |
|---|---|---|
| At least 90% of shown claims are really supported | 72.0% (18 of 25, 95% range 52% to 86%) | missed |
| Checker precision of at least 90% | 72.0% (the same 25 claims) | missed |
| Checker and labels agree on at least 80% | 74.0% (37 of 50, 95% range 60% to 84%) | missed |
| At most half the unsupported claims of the plain LLM | 0.49 against 1.93 | met |
| At least 80% of explanations still show a claim | 88% | met |
| At least 95% of cited answers are valid JSON | 100% | met |

Seven of the 25 accepted claims I labelled were wrong. Five of those came from the plain LLM, mostly guesses about a cause in words the rules do not know, such as "the data was deemed untrustworthy". For claims with citations the checker was right on 14 of 16. Citations may make claims easier to check, but these groups are too small to be sure.

Six of the 25 rejected claims were true, all of them cited claims. In most of them the event or the order is in the lines, but in words the rules did not connect to the claim.

Here is one the checker caught. For block `blk_1572678816876531822` the model wrote "The root cause is likely a storage corruption or disk failure on the DataNodes". The seven lines it cited only show the block being marked invalid and deleted, so the claim was hidden.

Measured against my labels, the checker has a precision of 72.0% and a recall of 77.1% (recall is weighted by how common each verdict is).

Tokens and cost per explanation:

| Variant | Input tokens | Output tokens | Cost |
|---|---|---|---|
| Plain LLM | 1,793 | 145 | $0, the model runs on the laptop |
| Cited | 1,868 | 332 | $0 |
| Repair round, on top of cited | 2,637 | 448 | $0 |

All cited answers were valid JSON on the first try. In the repair round, 22 answers were not valid at first and had to be asked for again. After that all of them were. The next section has the cost on Amazon Bedrock.

I labelled the 50 claims, and I also built the checker, so labels from a second person would be stronger evidence. The rule I used is in [labelling_rule.md](results/labelling_rule.md) and every label is in [hand_labels.json](results/hand_labels.json). The full report is in [grounding.md](results/grounding.md).

### The same test on Amazon Bedrock

I ran the same 100 sessions again on Amazon Bedrock with Qwen3 32B, a larger model from the same family that is one generation older. The prompts and the frozen checker were the same. My 50 labels are for claims from `qwen3.5:9b`, so the numbers below are the checker's verdicts without the correction.

| | `qwen3.5:9b` on the laptop | Qwen3 32B on Bedrock |
|---|---|---|
| Cited claims the checker accepts | 46.7% | 79.4% |
| Unsupported claims per cited explanation, by the checker | 2.01 | 0.96 |
| Claims shown after the checker | 1.76 | 3.71 |
| Explanations that still show a claim | 88% | 99% |
| Claims shown after the checker and repair | 2.53 | 4.19 |
| Repair answers that needed a retry | 22 | 0 |
| Time for a cited answer | 21 s | 1.3 s |
| Cost of one explanation (cited answer plus repair) | $0, on the laptop | about $0.0008 |

Qwen3 32B cites much better. The checker hides fewer of its cited claims, so a reader sees about twice as many. Without citations it did only a little better than the small model (47.0% accepted against 42.5%).

These are only the checker's verdicts. When the checker accepted a claim from the small model, it was right 72% of the time. To know that rate for Qwen3 32B, I would have to label a sample of its claims too.

The cost uses $0.15 per million input tokens and $0.60 per million output tokens. All 100 sessions in four variants cost about $0.11. The full report is in [bedrock/grounding.md](results/bedrock/grounding.md).

### API speed (FR11)

| `POST /analyze` | Requests | p50 | p95 |
|---|---|---|---|
| Detection only | 500 | 3.8 ms | 4.4 ms |
| With an explanation, model answers already cached | 100 | 13.2 ms | 16.5 ms |

This is one request at a time against the Docker container on my laptop. A new explanation has to wait for the model, on average 21 seconds for the cited answer and another 27 seconds if claims need repair. See [latency.md](results/latency.md).

### Streaming (FR1, NFR11)

The replay worker reads the log line by line, as a live system would. It finds the template of each line with the saved Drain3 model and scores a block with the decision tree once the block has been quiet for 120 seconds of log time. A block often gets new lines hours later, for example when it is deleted. The worker keeps the full history of each block and scores it again every time it goes quiet.

| Measure | Value (this laptop) |
|---|---|
| Throughput, as fast as possible | 46,213 lines/s (all 11,175,629 lines in about 4 minutes) |
| Rate when set to 500 lines/s | 500 lines/s |
| Time to score a block once it goes quiet | 0.02 ms (batched model calls) |
| End-to-end delay for a decision | the 120 s quiet period in log time, plus the 0.02 ms above |
| Streaming decisions vs. labels | precision 0.998, recall 0.998, F1 0.998 |

The streaming scores match the batch ones. Half of these blocks were in the detector's training data, so this table says nothing about new data. See [streaming.md](results/streaming.md).

### Running on AWS

On December 21, 2026 I ran the app on AWS for a short test: the API and the replay worker on ECS Fargate (ARM), the database on RDS, the raw log and trained files in a private S3 bucket, explanations from Qwen3 32B on Amazon Bedrock, and metrics in CloudWatch. The API only accepted requests from my own address. I deleted all of it afterwards.

![The demo page served from AWS: the replay worker streaming the log at 500 lines per second, and a flagged session with five claims from Qwen3 32B, all supported by the checker](docs/aws_demo.jpg)

| Measure on AWS | Value |
|---|---|
| API, detection only (p50 / p95, timed by the app) | 54 / 62 ms |
| API, with an explanation from the cache | 150 / 174 ms |
| A new explanation from Qwen3 32B (one request) | 2.2 s |
| Replay worker set to 500 lines/s | 500 lines/s, 0.05 ms to score a block |

The API is slower here than on the laptop (3.8 ms and 13.2 ms). The likely reasons are the smallest database on offer, with 1 GB of memory for 3.85 GB of data, and the network between the app and the database. See [aws/latency.md](results/aws/latency.md), which also has the times measured from the laptop over the internet.

![The CloudWatch dashboard during the test: API latency, error rate, LLM tokens, unsupported claim rate, and the replay worker's speed](docs/aws_dashboard.png)

The latency peak at 21:50 is the one new Qwen3 32B answer. All other explanations came from the cache. The token chart counts the tokens of every answer the API served, cached ones included, so it shows more than Bedrock billed.

The test cost less than 10 cents, and nothing is left on AWS that costs money.

## How to run

Needs [Docker](https://www.docker.com/products/docker-desktop/) and, for explanations, [Ollama](https://ollama.com) with `qwen3.5:9b`. The scripts and tests also need [uv](https://docs.astral.sh/uv/).

To see it running:

```bash
git clone https://github.com/DarkMatter1217/logproof.git && cd logproof
docker compose up -d            # API and demo page on http://localhost:8000, plus the replay worker
```

The first start downloads the dataset (187 MB), loads it and trains the detectors, which took 4 minutes on my laptop with a fast connection, not counting the first image build. Later starts skip that. Explanations need Ollama running on the same machine. To set your own passwords, copy `.env.example` to `.env` and change them before the first start.

To rebuild the result tables:

```bash
./scripts/reproduce.sh          # data, parsing, SQL, detectors
./scripts/reproduce.sh --llm    # also the 100-session grounding run (about an hour and a half on a laptop)
```

To run the grounding test on Amazon Bedrock instead (needs an AWS login with Bedrock access, about $0.11 for 100 sessions):

```bash
export LOGPROOF_LLM_PROVIDER=bedrock-mantle LOGPROOF_LLM_MODEL=qwen.qwen3-32b LOGPROOF_AWS_REGION=us-west-2
export LOGPROOF_LLM_PRICE_INPUT_PER_MTOK=0.15 LOGPROOF_LLM_PRICE_OUTPUT_PER_MTOK=0.60 LOGPROOF_RESULTS_DIR=results/bedrock
uv run logproof evaluate --n 100
```

You do not need to store a key. Each request makes a short-term one from your AWS login, and it lasts an hour.

On a clean copy of this repo, the first script gave exactly the same row counts and detection scores. The grounding numbers will differ a little, because the model does not always give the same answer twice, even with a fixed seed. A saved label is only used when the model writes exactly the same claim again. The speed numbers come from `logproof replay --rate 0` and `scripts/benchmark_api.py`.

Loading the data again empties the tables first, including stored explanations and labels. Model answers stay in the cache, so `logproof evaluate --n 100` followed by `logproof import-labels results/hand_labels.json` and `logproof report` brings them back in seconds. I tested this in an empty database and got the same grounding tables, apart from the time column.

Individual steps:

```bash
uv run logproof ingest          # FR1 to FR4: parse 11.2M lines, Drain3, Postgres, sessions
uv run logproof queries         # FR3: run the 5 documented SQL queries
uv run logproof handcheck       # FR2: sheet of 200 random lines to check by hand
uv run logproof train           # FR5 to FR7: detectors on both splits, MLflow
uv run logproof evaluate --n 100   # FR10: explain 100 caught failures in 4 variants
uv run logproof label-sheet     # blind sheet of 50 claims to label by hand
uv run logproof import-labels results/hand_labels.csv --labeled-by "your name" && uv run logproof report
uv run python scripts/benchmark_api.py   # FR11: p50 and p95 of a running API
uv run logproof replay --rate 500  # stream the log through the detector
uv run logproof serve           # API on http://127.0.0.1:8000 (docs at /docs)
uv run pytest                   # tests
```

MLflow runs are stored in `artifacts/mlflow.db`; open them with `uv run mlflow ui --backend-store-uri sqlite:///artifacts/mlflow.db`.

### API

| Method | Path | What it does |
|---|---|---|
| POST | `/analyze` | `{"block_id": "..."}` or `{"lines": ["raw log line", ...]}`. Returns the anomaly score and, if flagged, a checked explanation with every claim's verdict and reasons |
| GET | `/sessions/{block_id}` | Lines, label, score and stored explanations for one block |
| GET | `/stream` | Replay worker progress and the latest flagged sessions |
| GET | `/metrics/summary` | p50 and p95 latency, LLM tokens, unsupported-claim rate |
| GET | `/docs` | OpenAPI docs |

Metrics are also printed in CloudWatch Embedded Metric Format, so on AWS they become CloudWatch metrics without extra code.

## Security and AWS permissions

- No passwords or keys are in the repo. Settings come from `.env`, which git ignores, and a secret scan runs in CI.
- The checker reads evidence lines as a separate Postgres user that can only read.
- On AWS the service gets one role with four permissions, listed in [app_role_policy.json](aws/app_role_policy.json):

| Permission | On what | Why |
|---|---|---|
| `s3:ListBucket` | the project bucket | Find the raw log and trained files |
| `s3:GetObject` | the project bucket | Read them |
| `bedrock-mantle:CreateInference` | Qwen3 32B in `us-west-2` only | Write explanations |
| `bedrock-mantle:CallWithBearerToken` | short-term keys only | Use the hour-long key each request signs |

The role cannot write to S3, call any other model or change anything in the account. The $5 a month budget alert and the script that stops idle services are in [aws/](aws/README.md).

## Project layout

```
  src/logproof/
    hdfs.py, replay.py, templates.py, ingest.py   parsing, Drain3, loading (FR1 to FR4)
    detect/                                       features, splits, models, MLflow (FR5 to FR7)
    explain/                                      LLM clients, prompts, explainer (FR8)
    check/checker.py                              the rule-based checker (FR9)
    evaluate.py                                   grounding harness and hand labels (FR10)
    api/                                          FastAPI app and demo page (FR11, FR12)
    worker.py                                     replay worker (FR1, NFR11)
    metrics.py                                    CloudWatch EMF metrics (NFR5)
    reports.py                                    writes the tables in results/
    cli.py, config.py, db.py, artifacts.py        commands, settings, database, files from S3
  sql/schema.sql, sql/queries.sql                 schema and documented queries (FR3)
  tests/                                          pytest (NFR3)
  results/                                        every number in this README
  scripts/                                        download, reproduce, API benchmark (NFR8, FR11)
  docker/, docker-compose.yml, Dockerfile         one-command start (NFR1)
  aws/                                            budget, permissions, dashboard, steps (NFR4 to NFR7)
```

## Limitations

- HDFS_v1 has no root-cause labels. The checker can say that a claim matches the lines it cites, but nobody can say from this data that the root cause is right.
- The checker matches names, events, times and counts. For a "because" it only checks that both sides appear, so it misses made-up links between real facts. Vague guesses can also pass when the rest of the sentence checks out.
- A claim that cites many lines is easier to pass. Three repaired claims passed while citing more than 20 lines each.
- There are only 50 labels, so the ranges are wide. I made them myself, and they are all for `qwen3.5:9b`. The Bedrock results have no labels.
- For 78 of the 100 sessions, the plain and cited answers came from the cache of an earlier, unfinished run with the same model and prompts. Every verdict was computed again with the frozen checker.
- Plain explanations are checked against the whole session, which is easier to pass than a check against a few cited lines.
- The API has no login. Run it on a laptop or for a short demo, and keep it off the open internet.
- I only tested one dataset, and it is a repetitive one, so most detection numbers are high.
- I checked the templates of 200 random lines by hand (FR2) and all were correct, but those lines only hit 10 of the 52 templates ([summary](results/handcheck_200_summary.md)).

## Dataset

LogProof uses the HDFS_v1 dataset from [Loghub](https://github.com/logpai/loghub). It is a log from the Hadoop Distributed File System (HDFS), collected while benchmark workloads ran in a private cloud.

### Download

The file is `HDFS_v1.zip` from [Zenodo record 8196385](https://zenodo.org/records/8196385). The zip is 186.6 MB and unzips to about 1.83 GB. Its MD5 checksum is `76a24b4d9a6164d543fb275f89773260`.

The raw data is not stored in this repository. Locally it goes in `data/raw/`, which is listed in `.gitignore`.

### What is inside the zip

| File | Size | What it holds |
|---|---|---|
| `HDFS.log` | 1.58 GB | The raw log, 11,175,629 lines. |
| `README.md` | 1.3 KB | A short description from Loghub and the papers to cite. |
| `preprocessed/anomaly_label.csv` | 18.6 MB | The labels. One row per block with two columns, `BlockId` and `Label` (`Normal` or `Anomaly`). |
| `preprocessed/HDFS.log_templates.csv` | 1.6 KB | 29 event templates (`E1` to `E29`) that Loghub pulled out of the log. |
| `preprocessed/Event_traces.csv` | 125.4 MB | One row per block with its events in order (for example `E5,E22,E5,...`), a `Label` column (`Success` or `Fail`), and `Type`, `TimeInterval` and `Latency` columns. |
| `preprocessed/Event_occurrence_matrix.csv` | 53.1 MB | One row per block with a count of how many times each of the 29 events happened, plus the same `Label` and `Type` columns. |
| `preprocessed/HDFS.npz` | 52.9 MB | A NumPy file with two arrays: `x_data` (the list of event IDs for each block) and `y_data` (`0` for normal, `1` for anomaly). Each has 575,061 entries. |

### What a log line looks like

These are the first two lines of `HDFS.log`:

```
081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block blk_-1608999687919862906 src: /10.250.19.102:54106 dest: /10.250.19.102:50010
081109 203518 35 INFO dfs.FSNamesystem: BLOCK* NameSystem.allocateBlock: /mnt/hadoop/mapred/system/job_200811092030_0001/job.jar. blk_-1608999687919862906
```

Each line has the same layout. The field names below are the ones Loghub uses.

| Field | Example | Meaning |
|---|---|---|
| Date | `081109` | Year, month, day (November 9, 2008) |
| Time | `203518` | Hour, minute, second (20:35:18) |
| Pid | `143` | A process number |
| Level | `INFO` | Log level |
| Component | `dfs.DataNode$DataXceiver` | The part of HDFS that wrote the line |
| Content | `Receiving block blk_...` | The message itself |

The lines end with Windows line endings (`\r\n`).

### Where the labels are

- The lines in `HDFS.log` do not say whether they are normal or not.
- The labels are in `preprocessed/anomaly_label.csv`, one per block. Out of 575,061 blocks, 558,223 are `Normal` and 16,838 are `Anomaly`.
- To link a log line to its label, take the block ID (the `blk_...` part) from the message and look it up in `anomaly_label.csv`. Every line in `HDFS.log` has exactly one block ID.
- `Event_traces.csv` and `Event_occurrence_matrix.csv` carry the same labels under different names: `Success` means `Normal` and `Fail` means `Anomaly`. I checked all 575,061 blocks in both files and they match `anomaly_label.csv`.
- The `Type` column is empty for every normal block and holds a number for every failed one. The dataset does not say what these numbers mean.
- There are no labels for the root cause of a failure.

### Citation

The Loghub dataset is free for research or academic use and asks that these papers be cited:

- Wei Xu, Ling Huang, Armando Fox, David Patterson, Michael Jordan. [Detecting Large-Scale System Problems by Mining Console Logs](https://people.eecs.berkeley.edu/~jordan/papers/xu-etal-sosp09.pdf). SOSP 2009.
- Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu, Michael R. Lyu. [Loghub: A Large Collection of System Log Datasets for AI-driven Log Analytics](https://arxiv.org/abs/2008.06448). ISSRE 2023.
