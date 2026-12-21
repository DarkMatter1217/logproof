"""Trained files are fetched from S3 only when they are missing and an address is set."""

from pathlib import Path
from types import SimpleNamespace

from logproof import artifacts


class FakeS3:
    def __init__(self):
        self.calls = []

    def download_file(self, bucket, key, target):
        self.calls.append((bucket, key))
        Path(target).write_bytes(b"model")


def _settings(monkeypatch, tmp_path, uri):
    monkeypatch.setattr(artifacts, "get_settings", lambda: SimpleNamespace(artifacts_dir=tmp_path, artifacts_uri=uri))


def test_missing_file_is_downloaded_once(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, "s3://my-bucket/artifacts/")
    s3, path = FakeS3(), tmp_path / "models" / "tree.joblib"
    assert artifacts.ensure_local(path, s3).read_bytes() == b"model"
    artifacts.ensure_local(path, s3)
    assert s3.calls == [("my-bucket", "artifacts/models/tree.joblib")]
    assert not list(tmp_path.rglob("*.part"))


def test_nothing_is_downloaded_without_an_address(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, None)
    s3 = FakeS3()
    assert not artifacts.ensure_local(tmp_path / "x.bin", s3).exists()
    assert s3.calls == []
