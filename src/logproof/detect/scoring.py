"""Load the trained detector and score sessions (used by the API and the replay worker)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import joblib
import numpy as np

from logproof.artifacts import ensure_local
from logproof.config import get_settings
from logproof.detect.models import anomaly_score

DEFAULT_MODEL = "decision_tree-chronological"


@dataclass
class Detector:
    name: str
    model: object
    template_ids: list[int]

    def vector(self, template_seq: list[int]) -> np.ndarray:
        col = {t: i for i, t in enumerate(self.template_ids)}
        x = np.zeros((1, len(self.template_ids)), dtype=np.float32)
        for t in template_seq:
            if t in col:
                x[0, col[t]] += 1
        return x

    def score(self, template_seq: list[int]) -> tuple[float, bool]:
        x = self.vector(template_seq)
        return float(anomaly_score(self.model, x)[0]), bool(self.model.predict(x)[0])

    def score_many(self, seqs: list[list[int]]) -> list[tuple[float, bool]]:
        """Score many sessions in one model call (much faster than one by one)."""
        if not seqs:
            return []
        col = {t: i for i, t in enumerate(self.template_ids)}
        X = np.zeros((len(seqs), len(self.template_ids)), dtype=np.float32)
        for r, seq in enumerate(seqs):
            for t in seq:
                c = col.get(t)
                if c is not None:
                    X[r, c] += 1
        scores = anomaly_score(self.model, X)
        preds = self.model.predict(X)
        return [(float(s), bool(p)) for s, p in zip(scores, preds, strict=True)]


@lru_cache
def load_detector(name: str = DEFAULT_MODEL, models_dir: Path | None = None) -> Detector:
    path = (models_dir or get_settings().artifacts_dir / "models") / f"{name}.joblib"
    if models_dir is None:
        ensure_local(path)
    if not path.exists():
        raise FileNotFoundError(f"no trained model at {path}; run `logproof train` first")
    bundle = joblib.load(path)
    return Detector(name=name, model=bundle["model"], template_ids=bundle["template_ids"])
