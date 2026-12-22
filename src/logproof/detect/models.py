"""The detectors. Same family as loglizer: logistic regression, decision tree,
PCA (with the SPE / Q-statistic threshold) and Isolation Forest."""

from __future__ import annotations

import numpy as np
from sklearn.base import BaseEstimator, ClassifierMixin, TransformerMixin
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.tree import DecisionTreeClassifier


class TfIdf(BaseEstimator, TransformerMixin):
    """loglizer's term weighting: tf-idf over event counts, then zero mean."""

    def fit(self, X, y=None):
        n = X.shape[0]
        df = (X > 0).sum(axis=0)
        self.idf_ = np.log(n / (df + 1e-8))
        weighted = X * self.idf_
        self.mean_ = weighted.mean(axis=0)
        return self

    def transform(self, X):
        return X * self.idf_ - self.mean_


class PCADetector(BaseEstimator, ClassifierMixin):
    """Anomaly = large squared prediction error (SPE) outside the normal
    subspace. Threshold from the Q-statistic, as in Xu et al. (SOSP'09)."""

    def __init__(self, variance: float = 0.95, alpha: float = 3.2905):
        self.variance = variance
        self.alpha = alpha  # 3.2905 = 99.95% confidence, loglizer's default c_alpha

    def fit(self, X, y=None):
        self.pca_ = PCA(n_components=self.variance, svd_solver="full").fit(X)
        eig = np.linalg.eigvalsh(np.cov(X, rowvar=False))[::-1]
        rest = eig[self.pca_.n_components_:]
        phi = [np.sum(rest ** i) for i in (1, 2, 3)]
        h0 = 1.0 - 2 * phi[0] * phi[2] / (3.0 * phi[1] ** 2)
        self.threshold_ = phi[0] * np.power(
            self.alpha * np.sqrt(2 * phi[1] * h0 ** 2) / phi[0] + 1.0 + phi[1] * h0 * (h0 - 1) / phi[0] ** 2,
            1.0 / h0,
        )
        self.classes_ = np.array([0, 1])
        return self

    def decision_function(self, X):
        recon = self.pca_.inverse_transform(self.pca_.transform(X))
        return np.sum((X - recon) ** 2, axis=1)

    def predict(self, X):
        return (self.decision_function(X) > self.threshold_).astype(int)


class IForestDetector(BaseEstimator, ClassifierMixin):
    """Unsupervised Isolation Forest; labels are never used in fit."""

    def __init__(self, contamination: float = 0.03, n_estimators: int = 200, random_state: int = 7):
        self.contamination = contamination
        self.n_estimators = n_estimators
        self.random_state = random_state

    def fit(self, X, y=None):
        self.model_ = IsolationForest(
            n_estimators=self.n_estimators, contamination=self.contamination,
            random_state=self.random_state, n_jobs=-1,
        ).fit(X)
        self.classes_ = np.array([0, 1])
        return self

    def decision_function(self, X):
        return -self.model_.score_samples(X)

    def predict(self, X):
        return (self.model_.predict(X) == -1).astype(int)


def count_vectors(seqs: list[list[int]], template_ids: list[int]) -> np.ndarray:
    """One row per session: how often each template occurs. Unknown templates are left out."""
    col = {t: i for i, t in enumerate(template_ids)}
    X = np.zeros((len(seqs), len(template_ids)), dtype=np.float32)
    for r, seq in enumerate(seqs):
        for t in seq:
            c = col.get(t)
            if c is not None:
                X[r, c] += 1
    return X


def build_models(seed: int) -> dict[str, tuple[object, bool]]:
    """name -> (estimator, uses_labels)."""
    return {
        "logistic_regression": (
            Pipeline([("tfidf", TfIdf()), ("lr", LogisticRegression(C=100, max_iter=2000, random_state=seed))]),
            True,
        ),
        "decision_tree": (DecisionTreeClassifier(random_state=seed), True),
        "pca": (Pipeline([("tfidf", TfIdf()), ("pca", PCADetector())]), False),
        "isolation_forest": (IForestDetector(random_state=seed), False),
    }


def anomaly_score(model, X) -> np.ndarray:
    if hasattr(model, "predict_proba"):
        try:
            return model.predict_proba(X)[:, 1]
        except AttributeError:
            pass
    return model.decision_function(X)

