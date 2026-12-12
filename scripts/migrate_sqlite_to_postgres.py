"""
migrate_sqlite_to_postgres.py
=============================
One-time, idempotent helper to copy existing users and reports from local
SQLite (outputs/reports.db) into PostgreSQL (DATABASE_URL / POSTGRES_URL).

Usage:
    $env:DATABASE_URL="postgresql://user:pass@host/dbname?sslmode=require"
    python scripts/migrate_sqlite_to_postgres.py
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import approval, auth, db


def migrate(sqlite_path: str, pg_conn: db.CompatConnection) -> tuple[int, int]:
    """Copy users and reports from ``sqlite_path`` into ``pg_conn``."""
    if not os.path.isfile(sqlite_path):
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")

    auth._create_tables(pg_conn)
    approval._create_tables(pg_conn)

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    try:
        tables = {
            r["name"]
            for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        user_count = 0
        if "users" in tables:
            users = src.execute(
                "SELECT username, password_hash, full_name, role, department, email, created_at FROM users"
            ).fetchall()
            for u in users:
                pg_conn.execute(
                    """
                    INSERT INTO users
                        (username, password_hash, full_name, role, department, email, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (username) DO NOTHING
                    """,
                    (
                        u["username"],
                        u["password_hash"],
                        u["full_name"],
                        u["role"],
                        u["department"],
                        u["email"],
                        u["created_at"],
                    ),
                )
                user_count += 1

        report_count = 0
        if "reports" in tables:
            reports = src.execute(
                """
                SELECT report_id, district, station, ward_input, period,
                       generated_at, approval_status, approved_by, approved_at,
                       rejection_reason, report_json
                FROM reports
                """
            ).fetchall()
            for r in reports:
                pg_conn.execute(
                    """
                    INSERT INTO reports
                        (report_id, district, station, ward_input, period,
                         generated_at, approval_status, approved_by, approved_at,
                         rejection_reason, report_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (report_id) DO NOTHING
                    """,
                    (
                        r["report_id"],
                        r["district"],
                        r["station"],
                        r["ward_input"],
                        r["period"],
                        r["generated_at"],
                        r["approval_status"],
                        r["approved_by"],
                        r["approved_at"],
                        r["rejection_reason"],
                        r["report_json"],
                    ),
                )
                report_count += 1

        pg_conn.commit()
        return user_count, report_count
    finally:
        src.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Migrate local SQLite users and reports into PostgreSQL."
    )
    parser.add_argument(
        "--sqlite-path",
        default=db.DEFAULT_SQLITE_PATH,
        help="Path to source SQLite database (default: outputs/reports.db)",
    )
    args = parser.parse_args()

    if not db.is_postgres():
        raise SystemExit(
            "Error: Set DATABASE_URL (or POSTGRES_URL) to your PostgreSQL connection string first."
        )

    with db.get_connection(init_key="migrate") as pg_conn:
        users_copied, reports_copied = migrate(args.sqlite_path, pg_conn)

    print(f"Migration complete: processed {users_copied} users and {reports_copied} reports.")


if __name__ == "__main__":
    main()
