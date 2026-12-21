"""Train and evaluate the detectors on both splits, log to MLflow and Postgres (FR5 to FR7)."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import f1_score, precision_score, recall_score

from logproof.config import get_settings
from logproof.db import connect
from logproof.detect.features import (
    SessionData,
    chronological_split,
    load_sessions,
    random_split,
    seen_in_training_share,
)
from logproof.detect.models import anomaly_score, build_models

log = logging.getLogger(__name__)

# loglizer's published HDFS results, for the comparison column.
LOGLIZER_F1 = {"logistic_regression": 0.933, "decision_tree": 0.998}
FEATURES = "drain3_event_counts"


@dataclass
class RunResult:
    run_id: str
    model: str
    split_name: str
    precision: float
    recall: float
    f1: float
    n_train: int
    n_test: int
    test_anomalies: int
    train_seconds: float
    unseen_n: int = 0
    unseen_anomalies: int = 0
    unseen_precision: float = 0.0
    unseen_recall: float = 0.0
    unseen_f1: float = 0.0


EXPERIMENT = "logproof-detectors"


def _use_experiment(mlflow, artifacts_dir: Path) -> None:
    """Keep the logged model files in artifacts/mlruns.

    MLflow remembers that folder as a full path when the experiment is created.
    The same folder has another path inside Docker, so a second path gets an
    experiment of its own instead of failing on a folder that does not exist.
    """
    location = (artifacts_dir.resolve() / "mlruns").as_uri()
    name = EXPERIMENT
    found = mlflow.get_experiment_by_name(name)
    if found is not None and found.artifact_location != location:
        name = f"{EXPERIMENT} ({artifacts_dir.resolve()})"
        found = mlflow.get_experiment_by_name(name)
    if found is None:
        mlflow.create_experiment(name, artifact_location=location)
    mlflow.set_experiment(name)


def _mlflow():
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    import mlflow

    settings = get_settings()
    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(f"sqlite:///{settings.artifacts_dir / 'mlflow.db'}")
    _use_experiment(mlflow, settings.artifacts_dir)
    return mlflow


def _save_split(conn, name: str, data: SessionData, train: np.ndarray, test: np.ndarray) -> None:
    conn.execute("DELETE FROM splits WHERE split_name = %s", (name,))
    with conn.cursor() as cur:
        with cur.copy("COPY splits (split_name, block_id, part) FROM STDIN") as copy:
            for idx, part in ((train, "train"), (test, "test")):
                for i in idx:
                    copy.write_row((name, data.block_ids[i], part))
    conn.commit()


def run_training(train_ratio: float = 0.5, only: list[str] | None = None) -> tuple[list[RunResult], dict]:
    settings = get_settings()
    mlflow = _mlflow()
    log.info("loading sessions from Postgres")
    data = load_sessions()
    splits = {
        "chronological": chronological_split(data, train_ratio),
        "random": random_split(data, train_ratio, settings.seed),
    }
    split_info = {}
    results: list[RunResult] = []
    models_dir = settings.artifacts_dir / "models"
    models_dir.mkdir(parents=True, exist_ok=True)

    with connect() as conn:
        conn.execute("DELETE FROM detector_runs")
        conn.commit()
        for split_name, (train, test) in splits.items():
            _save_split(conn, split_name, data, train, test)
            seen = seen_in_training_share(data.X, train, test)
            train_vectors = {row.tobytes() for row in data.X[train]}
            unseen = np.array([row.tobytes() not in train_vectors for row in data.X[test]])
            split_info[split_name] = {
                "train": len(train),
                "test": len(test),
                "train_anomaly_rate": float(data.y[train].mean()),
                "test_anomaly_rate": float(data.y[test].mean()),
                "test_seen_in_train": seen,
                "train_end": str(pd.Timestamp(data.first_ts[train].max())),
                "test_start": str(pd.Timestamp(data.first_ts[test].min())),
            }
            log.info("%s split: %s", split_name, split_info[split_name])

            for name, (model, uses_labels) in build_models(settings.seed).items():
                if only and name not in only:
                    continue
                run_id = f"{name}-{split_name}-{uuid.uuid4().hex[:6]}"
                started = time.monotonic()
                Xtr, ytr = data.X[train], data.y[train]
                model.fit(Xtr, ytr if uses_labels else None)
                fit_s = time.monotonic() - started
                pred = model.predict(data.X[test])
                score = anomaly_score(model, data.X[test])
                ytest = data.y[test]
                res = RunResult(
                    run_id=run_id, model=name, split_name=split_name,
                    precision=float(precision_score(ytest, pred, zero_division=0)),
                    recall=float(recall_score(ytest, pred, zero_division=0)),
                    f1=float(f1_score(ytest, pred, zero_division=0)),
                    n_train=len(train), n_test=len(test),
                    test_anomalies=int(ytest.sum()), train_seconds=fit_s,
                    unseen_n=int(unseen.sum()), unseen_anomalies=int(ytest[unseen].sum()),
                    unseen_precision=float(precision_score(ytest[unseen], pred[unseen], zero_division=0)),
                    unseen_recall=float(recall_score(ytest[unseen], pred[unseen], zero_division=0)),
                    unseen_f1=float(f1_score(ytest[unseen], pred[unseen], zero_division=0)),
                )
                results.append(res)
                log.info("%-20s %-13s P=%.3f R=%.3f F1=%.3f", name, split_name, res.precision, res.recall, res.f1)

                params = {
                    "model": name, "split": split_name, "train_ratio": train_ratio,
                    "features": FEATURES, "seed": settings.seed, "uses_labels": uses_labels,
                    "n_features": int(data.X.shape[1]),
                }
                metrics = {"precision": res.precision, "recall": res.recall, "f1": res.f1,
                           "train_seconds": fit_s, "test_seen_in_train": seen,
                           "unseen_precision": res.unseen_precision, "unseen_recall": res.unseen_recall,
                           "unseen_f1": res.unseen_f1}
                model_path = models_dir / f"{name}-{split_name}.joblib"
                joblib.dump({"model": model, "template_ids": data.template_ids}, model_path)

                with mlflow.start_run(run_name=run_id) as mrun:
                    mlflow.log_params(params)
                    mlflow.log_metrics(metrics)
                    mlflow.log_artifact(str(model_path), artifact_path="model")
                    mlflow_run_id = mrun.info.run_id

                conn.execute(
                    "INSERT INTO detector_runs (run_id, model, features, split_name, params, metrics, mlflow_run_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (run_id, name, FEATURES, split_name, json.dumps(params), json.dumps(metrics), mlflow_run_id),
                )
                with conn.cursor() as cur:
                    with cur.copy("COPY predictions (run_id, block_id, score, predicted) FROM STDIN") as copy:
                        for i, s, p in zip(test, score, pred, strict=True):
                            copy.write_row((run_id, data.block_ids[i], float(s), bool(p)))
                conn.commit()
    return results, split_info


def write_detection_report(results: list[RunResult], split_info: dict, train_ratio: float) -> str:
    settings = get_settings()
    by = {(r.model, r.split_name): r for r in results}
    names = {"logistic_regression": "Logistic regression", "decision_tree": "Decision tree",
             "pca": "PCA (unsupervised)", "isolation_forest": "Isolation Forest (unsupervised)"}
    out = [
        "# Detection results",
        "",
        f"Produced by `logproof train`. Features: event counts per block from the Drain3 templates. "
        f"Train share: {train_ratio:.0%} of sessions. Seed: {settings.seed}.",
        "",
        "| Model | Random P | Random R | Random F1 | Chronological P | Chronological R | Chronological F1 | loglizer F1 (published) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for key, label in names.items():
        r, c = by.get((key, "random")), by.get((key, "chronological"))
        if not r or not c:
            continue
        ref = f"{LOGLIZER_F1[key]:.3f}" if key in LOGLIZER_F1 else "n/a"
        out.append(
            f"| {label} | {r.precision:.3f} | {r.recall:.3f} | {r.f1:.3f} | "
            f"{c.precision:.3f} | {c.recall:.3f} | {c.f1:.3f} | {ref} |"
        )
    out += ["", "## Splits", "", "| | Random | Chronological |", "|---|---|---|"]
    rs, cs = split_info["random"], split_info["chronological"]
    out += [
        f"| Train sessions | {rs['train']:,} | {cs['train']:,} |",
        f"| Test sessions | {rs['test']:,} | {cs['test']:,} |",
        f"| Failure rate in train | {rs['train_anomaly_rate']:.2%} | {cs['train_anomaly_rate']:.2%} |",
        f"| Failure rate in test | {rs['test_anomaly_rate']:.2%} | {cs['test_anomaly_rate']:.2%} |",
        f"| Test sessions whose exact event counts also appear in train | {rs['test_seen_in_train']:.2%} | {cs['test_seen_in_train']:.2%} |",
        f"| Train ends / test starts | mixed | {cs['train_end']} / {cs['test_start']} |",
    ]
    out += [
        "",
        "## Scores on test sessions never seen in training",
        "",
        "Almost every test session repeats an event-count vector that is already in the training set, "
        "so the full-test scores mostly measure memory. This table keeps only the test sessions whose "
        "exact vector never appears in training.",
        "",
        "| Model | Random: unseen sessions (failed) | Random F1 | Chronological: unseen sessions (failed) | Chronological P | Chronological R | Chronological F1 |",
        "|---|---|---|---|---|---|---|",
    ]
    for key, label in names.items():
        r, c = by.get((key, "random")), by.get((key, "chronological"))
        if not r or not c:
            continue
        out.append(
            f"| {label} | {r.unseen_n:,} ({r.unseen_anomalies:,}) | {r.unseen_f1:.3f} | "
            f"{c.unseen_n:,} ({c.unseen_anomalies:,}) | {c.unseen_precision:.3f} | {c.unseen_recall:.3f} | {c.unseen_f1:.3f} |"
        )
    path = settings.results_dir / "detection.md"
    settings.results_dir.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n")
    (settings.results_dir / "detection.json").write_text(
        json.dumps({"runs": [r.__dict__ for r in results], "splits": split_info}, indent=2, default=str)
    )
    return str(path)
