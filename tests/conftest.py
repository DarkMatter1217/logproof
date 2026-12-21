"""Shared fixtures. Database tests run in a throwaway Postgres schema so they
never touch the real tables. They are skipped when Postgres is not reachable."""

from __future__ import annotations

import uuid

import psycopg
import pytest

from logproof.config import PROJECT_DIR, get_settings


@pytest.fixture
def pg_schema():
    try:
        conn = psycopg.connect(get_settings().database_url, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("Postgres is not running")
    schema = f"test_{uuid.uuid4().hex[:10]}"
    conn.execute(f"CREATE SCHEMA {schema}")
    conn.execute(f"SET search_path TO {schema}")
    conn.execute((PROJECT_DIR / "sql" / "schema.sql").read_text())
    conn.commit()
    try:
        yield conn
    finally:
        conn.rollback()
        conn.execute(f"DROP SCHEMA {schema} CASCADE")
        conn.commit()
        conn.close()
