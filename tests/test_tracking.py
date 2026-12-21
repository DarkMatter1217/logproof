"""Training in Docker and then on the host shares one MLflow database."""

import pytest

from logproof.detect.train import EXPERIMENT, _use_experiment

mlflow = pytest.importorskip("mlflow")


def test_a_second_path_to_the_same_database_can_still_log_model_files(tmp_path):
    mlflow.set_tracking_uri(f"sqlite:///{tmp_path / 'mlflow.db'}")
    model = tmp_path / "model.txt"
    model.write_text("x")

    _use_experiment(mlflow, tmp_path / "in_docker")
    # what the database looks like after a container used a path the host does not have
    assert mlflow.get_experiment_by_name(EXPERIMENT).artifact_location.endswith("in_docker/mlruns")

    for _ in range(2):  # the second round finds the experiment made by the first
        _use_experiment(mlflow, tmp_path / "on_host")
        with mlflow.start_run():
            mlflow.log_artifact(str(model), artifact_path="model")
    assert len(list((tmp_path / "on_host" / "mlruns").rglob("model.txt"))) == 2
    assert not (tmp_path / "in_docker").exists()
