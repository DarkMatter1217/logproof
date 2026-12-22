# Streaming replay

Produced by `logproof replay`. The worker reads HDFS.log, parses each line, finds its template with the saved Drain3 model, and scores a block with the chronological decision tree each time the block goes quiet for 120 s of log time. Measured on this machine, not on AWS.

| Measure | Value |
|---|---|
| Target rate | as fast as possible |
| Lines replayed | 11,175,629 |
| Throughput (parse + template + score + store) | 46,213 lines/s |
| Mean time to score a session once it goes quiet | 0.016 ms |
| Sessions scored | 575,061 |
| Streaming precision / recall / F1 against the labels | 0.998 / 0.998 / 0.998 |

This run covers the whole log, and half of these sessions were in the detector's training data. The scores show that streaming and batch give the same decisions. For scores on new data see [detection.md](detection.md).
