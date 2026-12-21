"""Trained files (template state, detector) that the image does not contain."""

from __future__ import annotations

import logging
from pathlib import Path

from logproof.config import get_settings

log = logging.getLogger(__name__)


def ensure_local(path: Path, s3_client=None) -> Path:
    """Fetch a missing artifact from S3 when LOGPROOF_ARTIFACTS_URI is set.

    Locally the files are on disk (written by ingest and train) and nothing
    happens. On AWS the container starts without them and downloads each one the
    first time it is needed.
    """
    settings = get_settings()
    if path.exists() or not settings.artifacts_uri:
        return path
    bucket, _, prefix = settings.artifacts_uri.removeprefix("s3://").partition("/")
    key = "/".join(p for p in (prefix.strip("/"), path.relative_to(settings.artifacts_dir).as_posix()) if p)
    if s3_client is None:
        import boto3

        s3_client = boto3.client("s3")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    log.info("downloading s3://%s/%s", bucket, key)
    s3_client.download_file(bucket, key, str(partial))
    partial.replace(path)
    return path
