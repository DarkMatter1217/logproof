"""Small Postgres helpers."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import psycopg

from logproof.config import DEFAULT_DATABASE_URL, DEFAULT_READER_DATABASE_URL, PROJECT_DIR, get_settings


def connect(url: str | None = None, **kwargs) -> psycopg.Connection:
    return psycopg.connect(url or get_settings().database_url, **kwargs)


def reader_url() -> str:
    """Address of the read-only user. Never falls back to the user that can write."""
    settings = get_settings()
    if settings.reader_database_url:
        return settings.reader_database_url
    if settings.database_url != DEFAULT_DATABASE_URL:
        raise ValueError("LOGPROOF_DATABASE_URL is set, so set LOGPROOF_READER_DATABASE_URL to the read-only user too")
    return DEFAULT_READER_DATABASE_URL


def connect_reader() -> psycopg.Connection:
    """Read-only connection used to fetch evidence lines for the checker."""
    conn = psycopg.connect(reader_url())
    conn.read_only = True
    return conn


@contextmanager
def transaction(url: str | None = None):
    with connect(url) as conn:
        with conn.cursor() as cur:
            yield cur
        conn.commit()


def apply_schema(conn: psycopg.Connection, path: Path | None = None) -> None:
    sql = (path or PROJECT_DIR / "sql" / "schema.sql").read_text()
    conn.execute(sql)
    conn.commit()
