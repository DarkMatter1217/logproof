"""Load the trained detector and score sessions (used by the API and the replay worker)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import joblib

from logproof.artifacts import ensure_local
from logproof.config import get_settings
from logproof.detect.models import anomaly_score, count_vectors

DEFAULT_MODEL = "decision_tree-chronological"


@dataclass
class Detector:
    name: str
    model: object
    template_ids: list[int]

    def score(self, template_seq: list[int]) -> tuple[float, bool]:
        return self.score_many([template_seq])[0]

    def score_many(self, seqs: list[list[int]]) -> list[tuple[float, bool]]:
        """Score many sessions in one model call (much faster than one by one)."""
        if not seqs:
            return []
        X = count_vectors(seqs, self.template_ids)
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
