# LogProof

[![CI](https://github.com/DarkMatter1217/logproof-/actions/workflows/ci.yml/badge.svg)](https://github.com/DarkMatter1217/logproof-/actions/workflows/ci.yml)

Root-cause explanations for system logs, backed by the log lines themselves.

> **Status:** the whole pipeline runs locally with Docker, Postgres and a local LLM (through Ollama). The grounding test has also been run on Amazon Bedrock. The app itself is not on AWS yet. The files and steps for that are in [aws/README.md](aws/README.md).

## Summary

LogProof is a tool that helps find out why a system failed by reading its logs. It goes through the logs, flags groups of related log lines (sessions) that look like they failed, and explains each one in plain sentences. Every sentence in an explanation has to point to the exact log lines it is based on.

A rule-based checker then reads those cited lines and rejects any claim they do not support. To see whether this actually helps, the project measures how many unsupported claims the checker removes compared with a plain explanation from a large language model (LLM).

**In short:** on 100 failed sessions, showing only the claims the checker accepts cut unsupported claims from about 1.9 to about 0.5 per explanation compared with a plain LLM. The checker is far from perfect, though: of the 25 accepted claims I labelled, only 18 were really supported ([details below](#grounding-o3-o4)).

![The demo page: a flagged session, four supported claims with the lines they cite, and one rejected guess about disk failure](docs/demo.png)

## Problem Statement

When a system fails, on-call engineers have to find the root cause somewhere in millions of log lines. The tools available today either flag a problem without explaining it, or explain it without showing any proof.

- **Detectors don't explain.** Classic log anomaly detectors mark a session as abnormal but say nothing about why. Researchers point out that admins need results they can understand before they can trust and act on automated analysis ([Chen et al.](https://ar5iv.labs.arxiv.org/html/2107.05908)).
- **LLM explanations can't be trusted yet.** A 2026 survey of 145 papers says that making LLM explanations stick to what the logs actually show is still an open problem for real-world use ([LLM4Log survey](https://zeyang919.github.io/paper/LLM4Log_Survey.pdf)).
- **Checking them is hard too.** A study done in industry found that practitioners judge log analysis output by how precisely it identifies the root cause, and that using an LLM to grade the output was not reliable enough to replace human judgment ([Chalmers thesis](https://odr.chalmers.se/bitstreams/24339a6c-f19b-4d8d-9a01-313811cb72b2/download)).

What is missing is an explanation an engineer can check line by line, along with a number that shows how often the explanation is actually supported by the logs. That is the gap LogProof is meant to fill.

## What is different from existing work

| Existing work | What it gives you | What it leaves out | What LogProof adds |
|---|---|---|---|
| [loglizer](https://github.com/logpai/loglizer) (classic detectors on HDFS) | A normal/abnormal label per session | Any reason why; scores on a random split that leaks | An explanation per flagged session, and scores on a chronological split plus on test sessions never seen in training |
| LLM log explainers (for example [Krone-viz](https://arxiv.org/abs/2605.09222)) | A readable explanation | Proof: you cannot tell which sentences the logs back up | Every claim cites line IDs; a checker marks each claim supported, unsupported or unverifiable, and only supported claims are shown |
| LLM-as-a-judge grading | A score for an explanation | Reliability ([a study in industry](https://odr.chalmers.se/bitstreams/24339a6c-f19b-4d8d-9a01-313811cb72b2/download) found it could not replace human judgment) | Deterministic rules you can read, with their precision and recall measured on 50 labelled claims |
| Plain "cite your sources" prompting | Citations | A check that the citations are right | A repair loop: rejected claims go back to the model with the checker's reasons, and the fixed claims are checked again |

Three things go further than the usual setup:

1. **Leakage made visible.** 99.95% of test sessions in a random split have an event-count vector that already appears in training, the same figure [this study](https://arxiv.org/pdf/2610.05807) reports. Even in the chronological split it is 99.75%. `results/detection.md` reports scores on the small set of test sessions that were never seen, which is where the models actually differ.
2. **A fourth variant: cited + checker + repair.** It shows whether the checker's feedback can win back claims instead of only deleting them.
3. **Absence and count rules.** The checker can verify "the block was never added to the blockMap" against the whole session, and "the block was received on two datanodes" against the cited lines.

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

A claim is one sentence. For cited explanations the evidence is the cited lines. For plain explanations (no citations) the evidence is the whole session, which is the most generous reading possible.

| Rule | What it checks | Example it rejects |
|---|---|---|
| R1 citations | Cited line IDs exist and belong to this session | Citing L999 when the session has no such line |
| R2 entities | Block IDs, node IPs, exception names, log levels, components, line IDs and long numbers in the claim appear in the evidence | "SocketTimeoutException" when the cited line says IOException |
| R3 events | HDFS events the claim describes (deleted, timed out, interrupted, replicated, ...) appear in the evidence. Causes HDFS_v1 never logs (disk failure, memory, CPU load, corruption, race conditions, ...) are rejected | "The write failed because the disk was full" |
| R4 absence | Events the claim says did not happen are missing from the whole session | "The block was never received" when a receiving line exists |
| R5 order | "A before B", "after A, B" match the timestamps and line order | "The exception came before the allocation" when it came after |
| R6 times | Clock times, dates and durations match the evidence | "at 21:00:00" when the line says 20:39:32 |
| R7 counts | "N times", "three exceptions", "two datanodes" match | "three datanodes" when the cited lines name two |

Verdicts: **supported** (at least one check applied and all passed), **unsupported** (a check failed), **unverifiable** (nothing in the claim could be checked, for example "this suggests an underlying issue"). Only supported claims are shown in the checked variants. Every rule has a passing and a failing test in `tests/test_checker.py`.

## Results

Codes such as FR9 or NFR7 are the numbers of the project's own requirements.

All numbers below were produced on a MacBook (24 GB) with the commands in "How to run". They are copied from `results/`.

### Parsing and storage (O1)

All 11,175,629 lines parsed and stored in about 100 seconds. 575,061 sessions built (558,223 normal, 16,838 failed), which matches `anomaly_label.csv` exactly, with no unlabelled blocks and no labels without lines. Drain3 found 52 templates. Each one maps cleanly to one of Loghub's 29 hand-made templates, and all 29 are covered: Drain3 is a finer split of the same events (for example it keeps the different exception types apart). See [ingest_report.md](results/ingest_report.md) and [sql_queries.md](results/sql_queries.md).

### Detection (O2)

Train on 50% of sessions, test on the other 50% (the same ratio loglizer uses for HDFS).

| Model | Random split F1 | Chronological split F1 | Chronological F1 on never-seen sessions | loglizer F1 (published) |
|---|---|---|---|---|
| Logistic regression | 0.970 | 0.890 | 0.850 | 0.933 |
| Decision tree | 0.998 | 0.998 | 0.969 | 0.998 |
| PCA (unsupervised) | 0.771 | 0.149 | 0.638 | |
| Isolation Forest (unsupervised) | 0.661 | 0.658 | 0.731 | |

The random-split numbers are close to loglizer's: the decision tree gets the same 0.998 and logistic regression is a little higher. Training on the first half of the log and testing on the second half hurts logistic regression (precision falls from 0.97 to 0.80) and almost wipes out PCA, while the decision tree holds up. The reason HDFS looks so easy is that 99.75% to 99.95% of test sessions repeat a pattern already in training. On the 710 chronological test sessions that are new, the decision tree still reaches 0.969, which is why it is the detector used downstream. Full table: [detection.md](results/detection.md).

### Grounding (O3, O4)

The decision tree caught 100 randomly picked failed sessions from the chronological test split. `qwen3.5:9b` explained each one in four ways. The checker was tuned on 16 sessions from the training half and on made-up test claims, then frozen before this run.

| Variant | Claims shown per explanation | Supported, by the checker | Really supported, corrected with labels | Unsupported claims shown per explanation, corrected | Explanations that still show a claim |
|---|---|---|---|---|---|
| Plain LLM, no citations | 3.48 | 42.5% | 44.4% | 1.93 | 100% |
| Cited, nothing hidden | 3.77 | 46.7% | 46.4% | 2.02 | 100% |
| Cited + checker | 1.76 | 100% | 72.0% | 0.49 | 88% |
| Cited + checker + repair | 2.53 | 100% | 72.0% | 0.71 | 96% |

The third column is the checker grading itself, so the two checked variants score 100% there by design. The columns marked "corrected" are the ones that count. For those, I labelled 50 claims on a sheet that hides the checker's verdict, and applied the rates found there to all the claims.

What this shows:

- **Asking for citations is not enough.** Cited explanations contain about as many unsupported claims as plain ones.
- **The checker removes about three quarters of the unsupported claims** compared with the plain LLM (0.49 against 1.93 per explanation). With only 50 labels, the true cut could be anywhere from about 60% to 86%. Part of the price is length: it shows about half as many claims.
- **The repair round wins claims back.** It shows 2.53 claims per explanation instead of 1.76, and still 63% fewer unsupported ones than the plain LLM.

The targets were written down before the run. Three were missed:

| Target | Measured | |
|---|---|---|
| At least 90% of shown claims are really supported | 72.0% (18 of 25, 95% range 52% to 86%) | missed |
| Checker precision of at least 90% | 72.0% (the same 25 claims) | missed |
| Checker and labels agree on at least 80% | 74.0% (37 of 50, 95% range 60% to 84%) | missed |
| At most half the unsupported claims of the plain LLM | 0.49 against 1.93 | met |
| At least 80% of explanations still show a claim | 88% | met |
| At least 95% of cited answers are valid JSON | 100% | met |

Where the checker goes wrong:

- **It accepts guesses it has no rule for.** Five of its seven wrong passes were plain LLM claims, mostly ones that guess a cause in words the rules do not know, such as "the data was deemed untrustworthy". For claims with citations it was right on 14 of 16. That is a hint that citations make claims easier to check, but the groups are too small to be sure.
- **It rejects true claims it cannot match.** All six wrong rejections were cited claims. The usual reason is an event or an order that is there in the lines, but in words the rules did not link to the claim.

An example of what it catches: for block `blk_1572678816876531822` the model wrote "The root cause is likely a storage corruption or disk failure on the DataNodes". The seven lines it cited only show the block being marked invalid and deleted, so the claim was hidden.

Against the labels, the checker's precision is 72.0% and its recall is 77.1% (recall is weighted by how common each verdict is).

Tokens and cost per explanation:

| Variant | Input tokens | Output tokens | Cost |
|---|---|---|---|
| Plain LLM | 1,793 | 145 | $0, the model runs on the laptop |
| Cited | 1,868 | 332 | $0 |
| Repair round, on top of cited | 2,637 | 448 | $0 |

All cited answers were valid JSON on the first try. In the repair round, 22 answers needed a logged retry and then were valid too. For the cost on Amazon Bedrock, see the next section.

**The labels.** I labelled the 50 claims. I also built the checker, so a second person labelling them would be stronger evidence. The rule used is in [labelling_rule.md](results/labelling_rule.md) and every label is in [hand_labels.json](results/hand_labels.json). The full report is in [grounding.md](results/grounding.md).

### The same test on Amazon Bedrock

I ran the same 100 sessions again on Amazon Bedrock, with Qwen3 32B, a larger but one generation older model from the same Qwen family. Nothing else changed: same prompts, same frozen checker, same sessions. My 50 labels are for `qwen3.5:9b` claims, so the numbers below are the checker's verdicts only, without the label correction.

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

What this shows:

- **Qwen3 32B cites better.** Far more of its cited claims match the lines they point to, so the checker hides fewer of them and a reader sees about twice as many claims.
- **Most of the gain is in cited claims.** Without citations, Qwen3 32B did only a little better (47.0% accepted against 42.5%).
- **Accepted is still not the same as true.** On the small model's claims the checker was right 72% of the time when it accepted one. That rate may be different for this model, and only labelling a sample of its claims would show it.

The cost uses $0.15 per million input tokens and $0.60 per million output tokens. All 100 sessions in four variants cost about $0.11. The full report is in [bedrock/grounding.md](results/bedrock/grounding.md).

### API speed (FR11)

| `POST /analyze` | Requests | p50 | p95 |
|---|---|---|---|
| Detection only | 500 | 3.8 ms | 4.4 ms |
| With an explanation, model answers already cached | 100 | 13.2 ms | 16.5 ms |

One request at a time against the Docker container on this laptop. A new explanation has to wait for the model: on average 21 seconds for the cited answer, plus 27 seconds if claims need repair. See [latency.md](results/latency.md).

### Streaming (FR1, NFR11)

The replay worker streams the whole log through the same path a live system would use: parse the line, find its template with the saved Drain3 model, keep the block open, and score it with the decision tree once the block has been quiet for 120 seconds of log time. Blocks often wake up again hours later (for example when they are deleted), so the worker keeps each block's full history and scores the whole block again every time it goes quiet.

| Measure | Value (this laptop, not AWS yet) |
|---|---|
| Throughput, as fast as possible | 46,213 lines/s (all 11,175,629 lines in about 4 minutes) |
| Rate when set to 500 lines/s | 500 lines/s |
| Time to score a block once it goes quiet | 0.02 ms (batched model calls) |
| End-to-end delay for a decision | the 120 s quiet period in log time, plus the 0.02 ms above |
| Streaming decisions vs. labels | precision 0.998, recall 0.998, F1 0.998 |

The streaming decisions match the batch ones. They are not a generalisation result, because half of these blocks were in the detector's training data. See [streaming.md](results/streaming.md).

## How to run

Needs [Docker](https://www.docker.com/products/docker-desktop/) and, for explanations, [Ollama](https://ollama.com) with `qwen3.5:9b`. The scripts and tests also need [uv](https://docs.astral.sh/uv/).

To see it running, one command is enough:

```bash
git clone https://github.com/DarkMatter1217/logproof-.git && cd logproof-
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

No key is stored anywhere: each request gets a short-term key, made from your AWS login, that lasts an hour.

On a clean copy of this repo, the first script gave exactly the same row counts and detection scores. The grounding numbers will come out close but not identical, because the model does not always give the same answer twice, even with a fixed seed. A saved label is only used when the model writes exactly the same claim again. The speed numbers come from `logproof replay --rate 0` and `scripts/benchmark_api.py`.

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
  sql/schema.sql, sql/queries.sql                 schema and documented queries (FR3)
  tests/                                          pytest (NFR3)
  results/                                        every number in this README
  scripts/                                        download, reproduce, API benchmark (NFR8, FR11)
  docker/, docker-compose.yml, Dockerfile         one-command start (NFR1)
  aws/                                            budget, permissions, dashboard, steps (NFR4 to NFR7)
```

## Limitations

- **Supported is not the same as correct.** HDFS_v1 has no root-cause labels, so the checker can only say that a claim matches the lines it cites, not that the root cause is right.
- **The checker is lexical.** It matches names, events, times and counts. It cannot judge a causal "because" beyond checking that both sides appear. It misses made-up links between real facts, and vague guesses can pass when the rest of the sentence checks out.
- **Long citation lists make a claim easier to pass.** Three repaired claims passed while citing more than 20 lines each. The checker does not punish citing more lines than needed.
- **The labels are few and come from one person.** Fifty claims give wide ranges, and I both labelled them and built the checker.
- **Some model answers were reused.** For 78 of the 100 sessions, the plain and cited answers came from the cache of an earlier, unfinished run with the same model and prompts. Every verdict was computed again with the frozen checker.
- **Plain explanations get the benefit of the doubt.** They are checked against the whole session, which is easier to pass than checking cited lines.
- **The API has no login.** It is meant for a laptop or a short demo, not for the open internet.
- **One dataset.** Everything here is HDFS_v1. Most detection numbers are high because the dataset is repetitive, as shown above.
- **Labels for one model only.** The corrected numbers come from `qwen3.5:9b` on Ollama. Qwen3 32B on Amazon Bedrock was only graded by the checker.
- **The template check covers common lines only.** I checked 200 random lines (FR2) and all were correct, but they hit only 10 of the 52 templates ([summary](results/handcheck_200_summary.md)).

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

- The labels are **not** in `HDFS.log`. The log lines have no normal or abnormal tag.
- The main label file is `preprocessed/anomaly_label.csv`. It labels whole blocks, not single lines. Out of 575,061 blocks, 558,223 are `Normal` and 16,838 are `Anomaly`.
- To link a log line to its label, take the block ID (the `blk_...` part) from the message and look it up in `anomaly_label.csv`. Every line in `HDFS.log` has exactly one block ID.
- `Event_traces.csv` and `Event_occurrence_matrix.csv` carry the same labels under different names: `Success` means `Normal` and `Fail` means `Anomaly`. I checked all 575,061 blocks in both files and they match `anomaly_label.csv`.
- The `Type` column is empty for every normal block and holds a number for every failed one. The dataset does not say what these numbers mean.
- There are no root-cause labels. The dataset only says whether a block is normal or not.

### Citation

The Loghub dataset is free for research or academic use and asks that these papers be cited:

- Wei Xu, Ling Huang, Armando Fox, David Patterson, Michael Jordan. [Detecting Large-Scale System Problems by Mining Console Logs](https://people.eecs.berkeley.edu/~jordan/papers/xu-etal-sosp09.pdf). SOSP 2009.
- Jieming Zhu, Shilin He, Pinjia He, Jinyang Liu, Michael R. Lyu. [Loghub: A Large Collection of System Log Datasets for AI-driven Log Analytics](https://arxiv.org/abs/2008.06448). ISSRE 2023.
