"""SQLite journal mode: WAL locally, DELETE on Azure's network storage (/home), never a crash on a typo."""
import importlib

db = importlib.import_module("app.storage.db")  # the module (app.storage also exports a function named `db`)


def test_journal_mode_default_is_wal(monkeypatch):
    monkeypatch.delenv("SQLITE_JOURNAL_MODE", raising=False)
    assert db.journal_mode() == "WAL"


def test_journal_mode_normalised_and_unknown_falls_back(monkeypatch):
    monkeypatch.setenv("SQLITE_JOURNAL_MODE", " delete ")
    assert db.journal_mode() == "DELETE"
    monkeypatch.setenv("SQLITE_JOURNAL_MODE", "wal2")
    assert db.journal_mode() == "DELETE"   # unknown -> the mode that is safe on network storage


def test_database_uses_configured_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("SQLITE_JOURNAL_MODE", "DELETE")
    engine = db.init_db(tmp_path / "j.db")
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA journal_mode").scalar().upper() == "DELETE"
