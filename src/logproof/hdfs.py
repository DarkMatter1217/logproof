"""Parsing helpers for HDFS log lines.

A line looks like this (Loghub field names in brackets):

    081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block blk_-16... src: /10.250.19.102:54106 dest: ...
    [Date] [Time] [Pid] [Level] [Component]:          [Content]
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

LINE_RE = re.compile(r"^(\d{6}) (\d{6}) (\d+) (\w+) ([^:]+): (.*)$")
BLOCK_RE = re.compile(r"blk_-?\d+")
IP_RE = re.compile(r"/?\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
PATH_RE = re.compile(r"(?<!\S)/\S+")
NUM_RE = re.compile(r"(?<![\w.])-?\d+(?![\w.])")


class ParseError(ValueError):
    """Raised when a line does not match the HDFS header layout."""


@dataclass(frozen=True, slots=True)
class LogLine:
    line_id: int
    ts: datetime
    pid: int
    level: str
    component: str
    content: str
    block_id: str


def parse_ts(date: str, time: str) -> datetime:
    """Turn YYMMDD and HHMMSS into a datetime (HDFS_v1 is from 2008)."""
    return datetime(
        2000 + int(date[0:2]),
        int(date[2:4]),
        int(date[4:6]),
        int(time[0:2]),
        int(time[2:4]),
        int(time[4:6]),
    )


def extract_block_id(content: str) -> str | None:
    match = BLOCK_RE.search(content)
    return match.group(0) if match else None


def parse_line(line_id: int, raw: str) -> LogLine:
    """Split one raw line into header fields and message."""
    text = raw.rstrip("\r\n")
    match = LINE_RE.match(text)
    if not match:
        raise ParseError(f"line {line_id} does not match the HDFS layout: {text[:80]!r}")
    date, time, pid, level, component, content = match.groups()
    block_id = extract_block_id(content)
    if block_id is None:
        raise ParseError(f"line {line_id} has no block ID")
    return LogLine(
        line_id=line_id,
        ts=parse_ts(date, time),
        pid=int(pid),
        level=level,
        component=component,
        content=content,
        block_id=block_id,
    )


def mask_content(content: str) -> str:
    """Replace values that change from line to line before template mining.

    Drain3's docs recommend masking IDs and numbers so that lines with the
    same meaning end up in the same template.
    """
    content = BLOCK_RE.sub("<BLK>", content)
    content = IP_RE.sub("<IP>", content)
    content = PATH_RE.sub("<PATH>", content)
    return NUM_RE.sub("<NUM>", content)
