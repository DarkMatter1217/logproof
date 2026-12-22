"""Trained files (template state, detector) that the Docker image does not contain."""

import logging
from pathlib import Path, PurePosixPath

from logproof.config import get_settings

log = logging.getLogger(__name__)


def split_s3_uri(uri: str) -> tuple[str, str]:
    """Turn s3://bucket/some/key into ("bucket", "some/key")."""
    bucket, _, key = uri.removeprefix("s3://").partition("/")
    return bucket, key


def ensure_local(path: Path, s3_client=None) -> Path:
    """Download a missing artifact from S3 when LOGPROOF_ARTIFACTS_URI is set.

    On a laptop the files are already on disk (written by ingest and train) and
    nothing happens. A container on AWS starts without them and downloads each
    one the first time it is needed.
    """
    settings = get_settings()
    if path.exists() or not settings.artifacts_uri:
        return path
    import boto3

    bucket, prefix = split_s3_uri(settings.artifacts_uri)
    key = str(PurePosixPath(prefix) / path.relative_to(settings.artifacts_dir))
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    log.info("downloading s3://%s/%s", bucket, key)
    (s3_client or boto3.client("s3")).download_file(bucket, key, str(partial))
    partial.replace(path)  # only a finished download gets the real name
    return path
