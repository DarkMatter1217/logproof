"""Shared fixtures. Database tests run in a throwaway Postgres schema so they
never touch the real tables. They are skipped when Postgres is not reachable."""

import uuid

import psycopg
import pytest

from logproof.config import get_settings
from logproof.db import apply_schema


@pytest.fixture(autouse=True)
def results_go_to_a_temporary_folder(monkeypatch, tmp_path):
    """No test may write to the real results/ folder."""
    monkeypatch.setenv("LOGPROOF_RESULTS_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def pg_schema():
    try:
        conn = psycopg.connect(get_settings().database_url, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("Postgres is not running")
    schema = f"test_{uuid.uuid4().hex[:10]}"
    conn.execute(f"CREATE SCHEMA {schema}")
    conn.execute(f"SET search_path TO {schema}")
    apply_schema(conn)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.execute(f"DROP SCHEMA {schema} CASCADE")
        conn.commit()
        conn.close()
