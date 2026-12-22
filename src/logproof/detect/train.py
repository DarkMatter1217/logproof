"""Train and evaluate the detectors on both splits, log to MLflow and Postgres (FR5 to FR7)."""

import json
import logging
import os
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

import joblib
import numpy as np
from sklearn.metrics import precision_recall_fscore_support

from logproof.config import get_settings
from logproof.db import connect
from logproof.detect.features import (
    SessionData,
    chronological_split,
    load_sessions,
    random_split,
    unseen_in_training,
)
from logproof.detect.models import anomaly_score, build_models
from logproof.reports import table, write_result

log = logging.getLogger(__name__)

# loglizer's published HDFS results, for the comparison column.
LOGLIZER_F1 = {"logistic_regression": 0.933, "decision_tree": 0.998}
FEATURES = "drain3_event_counts"
EXPERIMENT = "logproof-detectors"
MODEL_NAMES = {
    "logistic_regression": "Logistic regression",
    "decision_tree": "Decision tree",
    "pca": "PCA (unsupervised)",
    "isolation_forest": "Isolation Forest (unsupervised)",
}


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
    # The same scores on the test sessions whose event counts never appear in training.
    unseen_n: int
    unseen_anomalies: int
    unseen_precision: float
    unseen_recall: float
    unseen_f1: float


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
    with conn.cursor() as cur, cur.copy("COPY splits (split_name, block_id, part) FROM STDIN") as copy:
        for part, rows in (("train", train), ("test", test)):
            for block_id in data.block_ids[rows]:
                copy.write_row((name, block_id, part))
    conn.commit()


def _scores(y: np.ndarray, predicted: np.ndarray) -> list[float]:
    """Precision, recall and F1 for the failed sessions."""
    scores = precision_recall_fscore_support(y, predicted, average="binary", zero_division=0)
    return [float(x) for x in scores[:3]]


def _save_run(conn, mlflow, res: RunResult, params: dict, metrics: dict, model_path: Path, predictions) -> None:
    """Log one trained model to MLflow, and its test predictions to Postgres."""
    with mlflow.start_run(run_name=res.run_id) as run:
        mlflow.log_params(params)
        mlflow.log_metrics(metrics)
        mlflow.log_artifact(str(model_path), artifact_path="model")
    conn.execute(
        "INSERT INTO detector_runs (run_id, model, features, split_name, params, metrics, mlflow_run_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (res.run_id, res.model, FEATURES, res.split_name, json.dumps(params), json.dumps(metrics), run.info.run_id),
    )
    copy_sql = "COPY predictions (run_id, block_id, score, predicted) FROM STDIN"
    with conn.cursor() as cur, cur.copy(copy_sql) as copy:
        for block_id, score, predicted in predictions:
            copy.write_row((res.run_id, block_id, float(score), bool(predicted)))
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
            X_test, y_test = data.X[test], data.y[test]
            unseen = unseen_in_training(data.X, train, test)
            seen_rate = float((~unseen).mean())
            split_info[split_name] = {
                "train": len(train),
                "test": len(test),
                "train_anomaly_rate": float(data.y[train].mean()),
                "test_anomaly_rate": float(y_test.mean()),
                "test_seen_in_train": seen_rate,
                "train_end": str(data.first_ts[train].max().item()),
                "test_start": str(data.first_ts[test].min().item()),
            }
            log.info("%s split: %s", split_name, split_info[split_name])

            for name, (model, uses_labels) in build_models(settings.seed).items():
                if only and name not in only:
                    continue
                started = time.monotonic()
                model.fit(data.X[train], data.y[train] if uses_labels else None)
                train_seconds = time.monotonic() - started
                predicted = model.predict(X_test)
                precision, recall, f1 = _scores(y_test, predicted)
                unseen_precision, unseen_recall, unseen_f1 = _scores(y_test[unseen], predicted[unseen])
                metrics = {"precision": precision, "recall": recall, "f1": f1, "train_seconds": train_seconds,
                           "unseen_precision": unseen_precision, "unseen_recall": unseen_recall, "unseen_f1": unseen_f1}
                res = RunResult(
                    run_id=f"{name}-{split_name}-{uuid.uuid4().hex[:6]}", model=name, split_name=split_name,
                    n_train=len(train), n_test=len(test), test_anomalies=int(y_test.sum()),
                    unseen_n=int(unseen.sum()), unseen_anomalies=int(y_test[unseen].sum()), **metrics,
                )
                results.append(res)
                log.info("%-20s %-13s P=%.3f R=%.3f F1=%.3f", name, split_name, precision, recall, f1)

                params = {"model": name, "split": split_name, "train_ratio": train_ratio, "features": FEATURES,
                          "seed": settings.seed, "uses_labels": uses_labels, "n_features": data.X.shape[1]}
                model_path = models_dir / f"{name}-{split_name}.joblib"
                joblib.dump({"model": model, "template_ids": data.template_ids}, model_path)
                predictions = zip(data.block_ids[test], anomaly_score(model, X_test), predicted, strict=True)
                _save_run(conn, mlflow, res, params, {**metrics, "test_seen_in_train": seen_rate}, model_path, predictions)
    return results, split_info


def write_detection_report(results: list[RunResult], split_info: dict, train_ratio: float) -> Path:
    by_split = {(r.model, r.split_name): r for r in results}
    scores, unseen_scores = [], []
    for key, label in MODEL_NAMES.items():
        r, c = by_split.get((key, "random")), by_split.get((key, "chronological"))
        if not r or not c:  # left out with --only
            continue
        published = f"{LOGLIZER_F1[key]:.3f}" if key in LOGLIZER_F1 else "n/a"
        scores.append((label, *(f"{x:.3f}" for x in (r.precision, r.recall, r.f1, c.precision, c.recall, c.f1)), published))
        unseen_scores.append((label, f"{r.unseen_n:,} ({r.unseen_anomalies:,})", f"{r.unseen_f1:.3f}",
                              f"{c.unseen_n:,} ({c.unseen_anomalies:,})", f"{c.unseen_precision:.3f}",
                              f"{c.unseen_recall:.3f}", f"{c.unseen_f1:.3f}"))
    rs, cs = split_info["random"], split_info["chronological"]
    write_result("detection.json", [json.dumps({"runs": [asdict(r) for r in results], "splits": split_info}, indent=2)])
    return write_result("detection.md", [
        "# Detection results",
        "",
        "Produced by `logproof train`. Features: event counts per block from the Drain3 templates. "
        f"Train share: {train_ratio:.0%} of sessions. Seed: {get_settings().seed}.",
        "",
        *table(["Model", "Random P", "Random R", "Random F1", "Chronological P", "Chronological R", "Chronological F1",
                "loglizer F1 (published)"], scores),
        "",
        "## Splits",
        "",
        *table(["Measure", "Random", "Chronological"], [
            ("Train sessions", f"{rs['train']:,}", f"{cs['train']:,}"),
            ("Test sessions", f"{rs['test']:,}", f"{cs['test']:,}"),
            ("Failure rate in train", f"{rs['train_anomaly_rate']:.2%}", f"{cs['train_anomaly_rate']:.2%}"),
            ("Failure rate in test", f"{rs['test_anomaly_rate']:.2%}", f"{cs['test_anomaly_rate']:.2%}"),
            ("Test sessions whose exact event counts also appear in train", f"{rs['test_seen_in_train']:.2%}",
             f"{cs['test_seen_in_train']:.2%}"),
            ("Train ends / test starts", "mixed", f"{cs['train_end']} / {cs['test_start']}"),
        ]),
        "",
        "## Scores on test sessions never seen in training",
        "",
        "Almost every test session repeats an event-count vector that is already in the training set, "
        "so the full-test scores mostly measure memory. This table keeps only the test sessions whose "
        "exact vector never appears in training.",
        "",
        *table(["Model", "Random: unseen sessions (failed)", "Random F1", "Chronological: unseen sessions (failed)",
                "Chronological P", "Chronological R", "Chronological F1"], unseen_scores),
    ])
