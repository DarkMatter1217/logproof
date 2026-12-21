"""Reading HDFS.log with stable line IDs, and replaying it as a stream."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path


def split_lines(body, chunk_size: int = 1 << 20) -> Iterator[str]:
    """Lines of a byte stream with their line endings kept, as reading the file gives them.

    HDFS.log ends every line with \\r\\n and has no \\r anywhere else, so splitting on
    \\n gives the same lines (and line IDs) as reading the local file.
    """
    rest = b""
    while chunk := body.read(chunk_size):
        *lines, rest = (rest + chunk).split(b"\n")
        for line in lines:
            yield (line + b"\n").decode("utf-8")
    if rest:
        yield rest.decode("utf-8")


def _lines(source: str | Path, s3_client=None) -> Iterator[str]:
    text = str(source)
    if text.startswith("s3://"):
        bucket, _, key = text[len("s3://"):].partition("/")
        if s3_client is None:
            import boto3

            s3_client = boto3.client("s3")
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"]
        try:
            yield from split_lines(body)
        finally:
            body.close()
    else:
        with Path(source).open("r", encoding="utf-8", newline="") as handle:
            yield from handle


def iter_raw_lines(source: str | Path, start: int = 1, limit: int | None = None,
                   s3_client=None) -> Iterator[tuple[int, str]]:
    """Yield (line_id, raw_line). line_id is the 1-based line number in the file.

    source is a local path or an s3://bucket/key address (on AWS the raw log is
    read from S3). Because the ID is the position in the file, the same line
    gets the same ID on every run and on every machine.
    """
    end = None if limit is None else start + limit
    for line_id, raw in enumerate(_lines(source, s3_client), start=1):
        if line_id < start:
            continue
        if end is not None and line_id >= end:
            break
        yield line_id, raw


def replay(
    lines: Iterator[tuple[int, str]],
    rate: float,
    clock=time.monotonic,
    sleep=time.sleep,
) -> Iterator[tuple[int, str]]:
    """Re-emit lines at a fixed rate in lines per second.

    rate <= 0 means "as fast as possible". The schedule is based on the start
    time, so small delays do not add up over a long replay.
    """
    if rate <= 0:
        yield from lines
        return
    interval = 1.0 / rate
    started = clock()
    for count, item in enumerate(lines):
        due = started + count * interval
        wait = due - clock()
        if wait > 0:
            sleep(wait)
        yield item
