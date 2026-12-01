"""The backfill must preserve normalized bindings and negotiation records."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing

import pytest

from scripts.apply_postgres_migrations import main as migrate
from scripts.migrate_sqlite_snapshot import import_snapshot, read_snapshot


@pytest.fixture
def legacy_sqlite(tmp_path):
    path = tmp_path / "sessions.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            """
            CREATE TABLE sessions(id TEXT PRIMARY KEY,data TEXT NOT NULL);
            CREATE TABLE session_contexts(session_id TEXT,tenant_id TEXT,portfolio_id TEXT,customer_id TEXT,debt_id TEXT);
            CREATE TABLE customers(id TEXT,tenant_id TEXT,full_name TEXT,cpf TEXT,phone TEXT,birth_date TEXT);
            CREATE TABLE portfolios(id TEXT,tenant_id TEXT,creditor_name TEXT);
            CREATE TABLE debts(id TEXT,tenant_id TEXT,product TEXT,data TEXT,eligibility TEXT,identity_policy TEXT);
            CREATE TABLE payment_agreements(agreement_id TEXT,origin_session_id TEXT,data TEXT);
            CREATE TABLE payment_instructions(payment_id TEXT,agreement_id TEXT,method TEXT,installment_number INTEGER,data TEXT);
            """
        )
        db.execute("INSERT INTO sessions VALUES (?,?)", ("bound", json.dumps({"identity_verified": True, "receipts": {"policy.md": {"snapshot_id": "snap", "hash": "abc"}}})))
        db.execute("INSERT INTO sessions VALUES (?,?)", ("unbound", json.dumps({"unbound_session": True})))
        db.execute("INSERT INTO customers VALUES (?,?,?,?,?,?)", ("customer", "tenant", "Test Customer", "123", "555", "2000-01-01"))
        db.execute("INSERT INTO portfolios VALUES (?,?,?)", ("portfolio", "tenant", "Test Bank"))
        db.execute("INSERT INTO debts VALUES (?,?,?,?,?,?)", ("debt", "tenant", "test_product", json.dumps({"debt_id": "debt", "current_amount": "100"}), "{}", "{}"))
        db.execute("INSERT INTO session_contexts VALUES (?,?,?,?,?)", ("bound", "tenant", "portfolio", "customer", "debt"))
        db.execute("INSERT INTO payment_agreements VALUES (?,?,?)", ("agreement", "bound", json.dumps({"agreement_id": "agreement"})))
        db.execute("INSERT INTO payment_instructions VALUES (?,?,?,?,?)", ("payment", "agreement", "boleto", 1, json.dumps({"payment_id": "payment"})))

    return path


def test_read_snapshot_rebuilds_bound_fixture_and_preserves_records(legacy_sqlite):
    snapshot = read_snapshot(legacy_sqlite)
    bound = snapshot["sessions"][0]
    assert bound[:5] == ("bound", "tenant", "portfolio", "customer", "debt")
    assert bound[5]["fixture"]["institution"] == "Test Bank"
    assert bound[5]["fixture"]["debt"]["current_amount"] == "100"
    assert snapshot["sessions"][1][5]["unbound_session"] is True
    assert snapshot["receipts"] == [("bound", "snap", "policy.md", "abc")]
    assert len(snapshot["agreements"]) == len(snapshot["instructions"]) == 1


def test_restore_consistent_sqlite_backup_in_disposable_postgres(
    legacy_sqlite, tmp_path, monkeypatch
):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    dsn = os.getenv("OSS_LEGACY_RESTORE_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires a fresh local PostgreSQL database named scaling_restore")
    options = conninfo_to_dict(dsn)
    assert options.get("host") == "127.0.0.1"
    assert options.get("hostaddr", "127.0.0.1") == "127.0.0.1"
    assert options.get("dbname") == "scaling_restore"
    with psycopg.connect(dsn) as db:
        assert not db.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema IN ('runtime', 'langgraph', 'okf') LIMIT 1"
        ).fetchone()

    path = tmp_path / "backup.sqlite3"
    with closing(sqlite3.connect(legacy_sqlite)) as source:
        source.execute("PRAGMA journal_mode=WAL")
        with closing(sqlite3.connect(path)) as backup:
            source.backup(backup)
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    snapshot = read_snapshot(path)
    assert snapshot == read_snapshot(legacy_sqlite)

    monkeypatch.setenv("SESSION_DATABASE_URL", dsn)
    migrate()
    import_snapshot(snapshot, dsn)
    with pytest.raises(ValueError, match="target_not_empty"):
        import_snapshot(snapshot, dsn)
    with psycopg.connect(dsn) as db:
        assert db.execute(
            "SELECT tenant_id, portfolio_id FROM runtime.sessions WHERE id='bound'"
        ).fetchone() == ("tenant", "portfolio")
        assert db.execute(
            "SELECT snapshot_id, path, content_hash FROM okf.receipts"
        ).fetchall() == [("snap", "policy.md", "abc")]
        assert db.execute(
            "SELECT payment_id, agreement_id FROM runtime.payment_instructions"
        ).fetchall() == [("payment", "agreement")]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == sha256
