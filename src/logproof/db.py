"""Small Postgres helpers."""

import psycopg
from psycopg.rows import dict_row

from logproof.config import DEFAULT_DATABASE_URL, DEFAULT_READER_DATABASE_URL, PROJECT_DIR, get_settings


def connect() -> psycopg.Connection:
    return psycopg.connect(get_settings().database_url)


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


def fetch_dicts(conn: psycopg.Connection, sql: str, params: tuple = ()) -> list[dict]:
    """Run a query and return each row as a dict, so columns are read by name."""
    return conn.cursor(row_factory=dict_row).execute(sql, params).fetchall()


def apply_schema(conn: psycopg.Connection) -> None:
    conn.execute((PROJECT_DIR / "sql" / "schema.sql").read_text())
    conn.commit()
