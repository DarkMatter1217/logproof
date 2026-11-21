# LogProof

Root-cause explanations for system logs, backed by the log lines themselves.

> **Note:** This project is a work in progress. More sections will be added to this README as the project is built.

## Summary

LogProof is a tool that helps find out why a system failed by reading its logs. It goes through the logs, flags groups of related log lines (sessions) that look like they failed, and explains each one in plain sentences. Every sentence in an explanation has to point to the exact log lines it is based on.

A rule-based checker then reads those cited lines and rejects any claim they do not support. To see whether this actually helps, the project measures how many unsupported claims the checker removes compared with a plain explanation from a large language model (LLM).

## Problem Statement

When a system fails, on-call engineers have to find the root cause somewhere in millions of log lines. The tools available today either flag a problem without explaining it, or explain it without showing any proof.

- **Detectors don't explain.** Classic log anomaly detectors mark a session as abnormal but say nothing about why. Researchers point out that admins need results they can understand before they can trust and act on automated analysis ([Chen et al.](https://ar5iv.labs.arxiv.org/html/2107.05908)).
- **LLM explanations can't be trusted yet.** A 2026 survey of 145 papers says that making LLM explanations stick to what the logs actually show is still an open problem for real-world use ([LLM4Log survey](https://zeyang919.github.io/paper/LLM4Log_Survey.pdf)).
- **Checking them is hard too.** A study done in industry found that practitioners judge log analysis output by how precisely it identifies the root cause, and that using an LLM to grade the output was not reliable enough to replace human judgment ([Chalmers thesis](https://odr.chalmers.se/bitstreams/24339a6c-f19b-4d8d-9a01-313811cb72b2/download)).

What is missing is an explanation an engineer can check line by line, along with a number that shows how often the explanation is actually supported by the logs. That is the gap LogProof is meant to fill.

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
