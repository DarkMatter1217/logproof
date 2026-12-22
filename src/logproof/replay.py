"""Reading HDFS.log with stable line IDs, and replaying it as a stream."""

import time
from collections.abc import Iterator
from contextlib import closing
from itertools import islice
from pathlib import Path

from logproof.artifacts import split_s3_uri


def _lines(source: str | Path, s3_client=None) -> Iterator[str]:
    """Lines with their line endings kept, from a local file or an s3:// address."""
    if str(source).startswith("s3://"):
        import boto3

        bucket, key = split_s3_uri(str(source))
        s3_client = s3_client or boto3.client("s3")
        with closing(s3_client.get_object(Bucket=bucket, Key=key)["Body"]) as body:
            for line in body.iter_lines(chunk_size=1024 * 1024, keepends=True):
                yield line.decode("utf-8")
    else:
        with open(source, encoding="utf-8", newline="") as handle:
            yield from handle


def iter_raw_lines(source: str | Path, start: int = 1, limit: int | None = None,
                   s3_client=None) -> Iterator[tuple[int, str]]:
    """Yield (line_id, raw_line). line_id is the line number in the file, counted from 1.

    Because the ID is the position in the file, a line has the same ID on every
    run and on every machine.
    """
    stop = None if limit is None else start - 1 + limit
    return islice(enumerate(_lines(source, s3_client), start=1), start - 1, stop)


def replay(lines: Iterator[tuple[int, str]], rate: float, clock=time.monotonic,
           sleep=time.sleep) -> Iterator[tuple[int, str]]:
    """Pass lines on at a fixed rate in lines per second (0 = as fast as possible).

    Each line is due at a time counted from the start, so small delays do not
    add up over a long replay.
    """
    started = clock()
    for count, item in enumerate(lines):
        if rate > 0:
            wait = started + count / rate - clock()
            if wait > 0:
                sleep(wait)
        yield item
