"""Session features and train/test splits for the detectors (FR5)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from logproof.db import connect
from logproof.detect.models import count_vectors


@dataclass
class SessionData:
    block_ids: np.ndarray        # (n,)
    first_ts: np.ndarray         # (n,) datetime64
    first_line_id: np.ndarray    # (n,)
    y: np.ndarray                # (n,) 1 = anomaly
    X: np.ndarray                # (n, n_templates) event counts
    template_ids: list[int]      # column order of X


def load_sessions() -> SessionData:
    """Read every session and turn its event sequence into a count vector."""
    with connect() as conn:
        template_ids = [r[0] for r in conn.execute("SELECT template_id FROM templates ORDER BY template_id")]
        rows = conn.execute(
            "SELECT block_id, first_ts, first_line_id, is_anomaly, event_seq FROM sessions"
        ).fetchall()
    X = count_vectors([seq for *_, seq in rows], template_ids)
    frame = pd.DataFrame(rows, columns=["block_id", "first_ts", "first_line_id", "is_anomaly", "event_seq"])
    return SessionData(
        block_ids=frame.block_id.to_numpy(),
        first_ts=frame.first_ts.to_numpy(),
        first_line_id=frame.first_line_id.to_numpy(),
        y=frame.is_anomaly.astype(int).to_numpy(),
        X=X,
        template_ids=template_ids,
    )


def chronological_split(data: SessionData, train_ratio: float) -> tuple[np.ndarray, np.ndarray]:
    """Train on the earliest sessions (by first timestamp), test on the rest.

    Timestamps only go down to the second, so ties are broken by the first
    line ID, which keeps the order the lines had in the file.
    """
    order = np.lexsort((data.first_line_id, data.first_ts))
    cut = int(len(order) * train_ratio)
    return np.sort(order[:cut]), np.sort(order[cut:])


def random_split(data: SessionData, train_ratio: float, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Shuffled split with a fixed seed, stratified so both parts keep the
    same share of failures."""
    rng = np.random.default_rng(seed)
    train, test = [], []
    for label in (0, 1):
        idx = np.flatnonzero(data.y == label)
        rng.shuffle(idx)
        cut = int(len(idx) * train_ratio)
        train.append(idx[:cut])
        test.append(idx[cut:])
    return np.sort(np.concatenate(train)), np.sort(np.concatenate(test))


def unseen_in_training(X: np.ndarray, train: np.ndarray, test: np.ndarray) -> np.ndarray:
    """For each test session: True if its exact count vector never appears in training.

    When few test sessions are unseen, the test set mostly repeats what the
    model has already seen, which makes scores look better than they are (the
    leakage the protocol study points out for random splits on HDFS).
    """
    seen = {row.tobytes() for row in X[train]}
    return np.array([row.tobytes() not in seen for row in X[test]])
