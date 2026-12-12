"""
test_db.py
==========
Unit tests for database backend selection, SQL translation, approval persistence,
and static asset serving after Vercel layout updates.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from scripts import migrate_sqlite_to_postgres
from src import approval, db


class TestDatabaseConfig:
    def test_postgres_scheme_normalized(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@host:5432/dbname")
        monkeypatch.delenv("POSTGRES_URL", raising=False)
        assert db.get_database_url() == "postgresql://user:pass@host:5432/dbname"
        assert db.is_postgres() is True

    def test_postgres_url_fallback_env(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setenv("POSTGRES_URL", "postgresql://user:pass@neon.tech/db")
        assert db.get_database_url() == "postgresql://user:pass@neon.tech/db"

    def test_vercel_sqlite_fallback_path(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("POSTGRES_URL", raising=False)
        monkeypatch.setenv("VERCEL", "1")
        assert db.get_default_sqlite_path() == "/tmp/reports.db"

    def test_local_sqlite_default_path(self, monkeypatch):
        monkeypatch.delenv("VERCEL", raising=False)
        assert db.get_default_sqlite_path().endswith(os.path.join("outputs", "reports.db"))

    def test_vercel_requires_postgres_by_default(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("POSTGRES_URL", raising=False)
        monkeypatch.delenv("POSTGRES_URL_NON_POOLING", raising=False)
        monkeypatch.delenv("ALLOW_EPHEMERAL_SQLITE", raising=False)
        monkeypatch.setenv("VERCEL", "1")
        with pytest.raises(RuntimeError, match="Permanent database required on Vercel"):
            db.get_connection()

    def test_vercel_allows_ephemeral_sqlite_only_when_opted_in(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("POSTGRES_URL", raising=False)
        monkeypatch.setenv("VERCEL", "1")
        monkeypatch.setenv("ALLOW_EPHEMERAL_SQLITE", "1")
        conn = db.get_connection(sqlite_path=str(tmp_path / "ephemeral.db"))
        conn.close()

    def test_compat_connection_translates_placeholders_for_postgres(self):
        executed = []

        class FakeCursor:
            def execute(self, sql, params):
                executed.append((sql, params))

            def fetchone(self):
                return {"count": 1}

        class FakeRawConn:
            def cursor(self):
                return FakeCursor()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                pass

        conn = db.CompatConnection(FakeRawConn(), "postgres")
        conn.execute("SELECT * FROM users WHERE username = ? AND role = ?", ("officer", "Environmental Officer"))
        assert executed == [
            ("SELECT * FROM users WHERE username = %s AND role = %s", ("officer", "Environmental Officer"))
        ]

    def test_postgres_disables_prepared_statements_for_pgbouncer(self, monkeypatch):
        captured = {}

        class FakeConn:
            def close(self):
                pass

        def fake_connect(url, **kwargs):
            captured["url"] = url
            captured["kwargs"] = kwargs
            return FakeConn()

        import psycopg
        monkeypatch.setattr(psycopg, "connect", fake_connect)
        monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@pooler.supabase.com:6543/postgres")
        conn = db.get_connection(init_fn=None)
        conn.close()
        assert captured["kwargs"].get("prepare_threshold") is None
        assert captured["kwargs"].get("connect_timeout") == 10


class TestApprovalPersistence:
    def test_approval_lifecycle_isolated_sqlite(self, tmp_path, monkeypatch):
        temp_db = str(tmp_path / "test_reports.db")
        monkeypatch.setattr(approval, "DB_PATH", temp_db)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("POSTGRES_URL", raising=False)

        draft = {
            "Report_ID": "RPT-TEST-001",
            "District": "CHENNAI",
            "Station": "Adyar",
            "Ward_Input": "Ward 170",
            "Period_Requested": "All available",
            "Generated_At": "2026-12-11T10:00:00Z",
        }
        approval.save_draft(draft)
        assert approval.get_report_status("RPT-TEST-001") == "DRAFT"

        assert approval.approve_report("RPT-TEST-001", "Dr. Test") is True
        assert approval.get_report_status("RPT-TEST-001") == "APPROVED"

        stats = approval.get_approval_stats()
        assert stats["approved"] == 1
        assert stats["total"] == 1

        loaded = approval.load_report_json("RPT-TEST-001")
        assert loaded["District"] == "CHENNAI"


class TestVercelStaticAndRoutes:
    def test_static_css_and_healthz_served(self):
        from app import app

        client = app.test_client()
        health = client.get("/healthz")
        assert health.status_code == 200
        payload = health.get_json()
        assert payload["status"] == "healthy"
        assert payload["database"] in ("sqlite", "postgres")
        assert "persistent" in payload

        css = client.get("/static/css/style.css")
        assert css.status_code == 200
        css.close()

    def test_sqlite_migration_helper(self, tmp_path):
        src_path = str(tmp_path / "src.db")
        dst_path = str(tmp_path / "dst.db")

        import sqlite3
        src = sqlite3.connect(src_path)
        src.execute(
            "CREATE TABLE users (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, "
            "full_name TEXT NOT NULL, role TEXT NOT NULL, department TEXT, email TEXT, created_at TEXT)"
        )
        src.execute(
            "INSERT INTO users VALUES ('u1', 'hash', 'User One', 'Environmental Officer', 'Dept', 'u1@example.com', '2026-01-01')"
        )
        src.execute(
            "CREATE TABLE reports (report_id TEXT PRIMARY KEY, district TEXT, station TEXT, "
            "ward_input TEXT, period TEXT, generated_at TEXT, approval_status TEXT, "
            "approved_by TEXT, approved_at TEXT, rejection_reason TEXT, report_json TEXT)"
        )
        src.execute(
            "INSERT INTO reports VALUES ('RPT-1', 'CHENNAI', 'Adyar', '', 'All', '2026-01-01', 'APPROVED', 'Dr. X', '2026-01-02', NULL, '{}')"
        )
        src.commit()
        src.close()

        with db.get_connection(sqlite_path=dst_path, init_key="mig_test") as dst_conn:
            u_cnt, r_cnt = migrate_sqlite_to_postgres.migrate(src_path, dst_conn)
            assert u_cnt == 1
            assert r_cnt == 1
            assert dst_conn.execute("SELECT role FROM users WHERE username = ?", ("u1",)).fetchone()["role"] == "Environmental Officer"
            assert dst_conn.execute("SELECT approval_status FROM reports WHERE report_id = ?", ("RPT-1",)).fetchone()["approval_status"] == "APPROVED"
