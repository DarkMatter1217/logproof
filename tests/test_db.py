"""The checker must read evidence as the read-only user (NFR7). No database needed."""

import pytest

from logproof import db
from logproof.config import DEFAULT_DATABASE_URL, Settings


def _use(monkeypatch, **values):
    settings = Settings(_env_file=None, **values)
    monkeypatch.setattr(db, "get_settings", lambda: settings)


@pytest.fixture(autouse=True)
def no_urls_from_the_environment(monkeypatch):
    monkeypatch.delenv("LOGPROOF_DATABASE_URL", raising=False)
    monkeypatch.delenv("LOGPROOF_READER_DATABASE_URL", raising=False)


def test_without_settings_the_docker_read_only_user_is_used(monkeypatch):
    _use(monkeypatch)
    assert "logproof_reader" in db.reader_url()
    assert db.reader_url() != DEFAULT_DATABASE_URL


def test_the_configured_reader_is_used(monkeypatch):
    _use(monkeypatch, database_url="postgresql://w@host/db", reader_database_url="postgresql://r@host/db")
    assert db.reader_url() == "postgresql://r@host/db"


def test_changing_only_the_writer_address_stops_with_an_error(monkeypatch):
    _use(monkeypatch, database_url="postgresql://w@host/db")
    with pytest.raises(ValueError, match="LOGPROOF_READER_DATABASE_URL"):
        db.reader_url()
