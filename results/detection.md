# Detection results

Produced by `logproof train`. Features: event counts per block from the Drain3 templates. Train share: 50% of sessions. Seed: 7.

| Model | Random P | Random R | Random F1 | Chronological P | Chronological R | Chronological F1 | loglizer F1 (published) |
|---|---|---|---|---|---|---|---|
| Logistic regression | 0.971 | 0.969 | 0.970 | 0.803 | 0.999 | 0.890 | 0.933 |
| Decision tree | 0.998 | 0.998 | 0.998 | 1.000 | 0.995 | 0.998 | 0.998 |
| PCA (unsupervised) | 0.975 | 0.637 | 0.771 | 0.617 | 0.085 | 0.149 | n/a |
| Isolation Forest (unsupervised) | 0.696 | 0.629 | 0.661 | 0.701 | 0.620 | 0.658 | n/a |

## Splits

| | Random | Chronological |
|---|---|---|
| Train sessions | 287,530 | 287,530 |
| Test sessions | 287,531 | 287,531 |
| Failure rate in train | 2.93% | 3.54% |
| Failure rate in test | 2.93% | 2.32% |
| Test sessions whose exact event counts also appear in train | 99.95% | 99.75% |
| Train ends / test starts | mixed | 2008-11-11T02:38:12.000000000 / 2008-11-11T02:38:12.000000000 |

## Scores on test sessions never seen in training

Almost every test session repeats an event-count vector that is already in the training set, so the full-test scores mostly measure memory. This table keeps only the test sessions whose exact vector never appears in training.

| Model | Random: unseen sessions (failed) | Random F1 | Chronological: unseen sessions (failed) | Chronological P | Chronological R | Chronological F1 |
|---|---|---|---|---|---|---|
| Logistic regression | 146 (113) | 0.924 | 710 (527) | 0.744 | 0.992 | 0.850 |
| Decision tree | 146 (113) | 0.905 | 710 (527) | 1.000 | 0.939 | 0.969 |
| PCA (unsupervised) | 146 (113) | 0.860 | 710 (527) | 0.988 | 0.471 | 0.638 |
| Isolation Forest (unsupervised) | 146 (113) | 0.827 | 710 (527) | 0.691 | 0.776 | 0.731 |
