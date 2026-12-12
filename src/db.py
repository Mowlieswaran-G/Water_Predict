"""
db.py
=====
Unified database connection adapter supporting:
1. PostgreSQL via `psycopg` when `DATABASE_URL` (or `POSTGRES_URL`) is set
   (recommended for Vercel / serverless permanent persistence).
2. Local SQLite (`outputs/reports.db` locally, or `/tmp/reports.db` on Vercel
   if no external database URL is configured).
"""

from __future__ import annotations

import logging
import os
import sqlite3
from typing import Any, Callable

logger = logging.getLogger(__name__)

_BASE_DIR = os.path.dirname(os.path.dirname(__file__))
DEFAULT_SQLITE_PATH = os.path.join(_BASE_DIR, "outputs", "reports.db")
VERCEL_SQLITE_PATH = "/tmp/reports.db"

_INITIALIZED_TARGETS: set[str] = set()


def get_database_url() -> str | None:
    """Return configured PostgreSQL connection URL, if any."""
    url = (
        os.environ.get("DATABASE_URL")
        or os.environ.get("POSTGRES_URL")
        or os.environ.get("POSTGRES_URL_NON_POOLING")
        or ""
    ).strip()
    if not url:
        return None
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def is_postgres() -> bool:
    """Return True when configured to use PostgreSQL."""
    return get_database_url() is not None


def get_default_sqlite_path() -> str:
    """Return default SQLite path, using /tmp on Vercel's read-only filesystem."""
    if os.environ.get("VERCEL"):
        return VERCEL_SQLITE_PATH
    return DEFAULT_SQLITE_PATH


class CompatConnection:
    """Thin wrapper normalizing sqlite3 and psycopg (PostgreSQL) connections."""

    def __init__(self, conn: Any, backend: str) -> None:
        self._conn = conn
        self.backend = backend

    def execute(self, sql: str, params: tuple | list = ()) -> Any:
        if self.backend == "postgres":
            pg_sql = sql.replace("?", "%s")
            cur = self._conn.cursor()
            cur.execute(pg_sql, tuple(params))
            return cur
        return self._conn.execute(sql, tuple(params))

    def cursor(self) -> Any:
        return CompatCursor(self._conn.cursor(), self.backend)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> CompatConnection:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()


class CompatCursor:
    """Thin cursor wrapper converting `?` placeholders for PostgreSQL."""

    def __init__(self, cur: Any, backend: str) -> None:
        self._cur = cur
        self.backend = backend

    def execute(self, sql: str, params: tuple | list = ()) -> CompatCursor:
        if self.backend == "postgres":
            sql = sql.replace("?", "%s")
        self._cur.execute(sql, tuple(params))
        return self

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cur.fetchall()

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


def get_connection(
    sqlite_path: str | None = None,
    init_fn: Callable[[CompatConnection], None] | None = None,
    init_key: str = "default",
) -> CompatConnection:
    """
    Open a database connection (PostgreSQL if configured, otherwise SQLite).

    Runs ``init_fn`` once per target key (and re-runs for SQLite if the file
    does not yet exist on disk).
    """
    pg_url = get_database_url()
    if pg_url:
        import psycopg
        from psycopg.rows import dict_row

        raw_conn = psycopg.connect(
            pg_url,
            row_factory=dict_row,
            connect_timeout=10,
            prepare_threshold=None,
        )
        conn = CompatConnection(raw_conn, "postgres")
        cache_key = f"pg:{init_key}:{pg_url}"
        if init_fn is not None and cache_key not in _INITIALIZED_TARGETS:
            init_fn(conn)
            _INITIALIZED_TARGETS.add(cache_key)
        return conn

    if os.environ.get("VERCEL") and os.environ.get("ALLOW_EPHEMERAL_SQLITE") != "1":
        raise RuntimeError(
            "Permanent database required on Vercel: set DATABASE_URL (or POSTGRES_URL) "
            "to a PostgreSQL connection string (e.g., Neon or Supabase). "
            "Vercel's local filesystem is ephemeral and cannot persist SQLite permanently."
        )

    db_path = sqlite_path or get_default_sqlite_path()
    db_dir = os.path.dirname(db_path)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    file_existed = os.path.exists(db_path)
    raw_conn = sqlite3.connect(db_path)
    raw_conn.row_factory = sqlite3.Row
    conn = CompatConnection(raw_conn, "sqlite")

    cache_key = f"sqlite:{init_key}:{os.path.abspath(db_path)}"
    if init_fn is not None and (not file_existed or cache_key not in _INITIALIZED_TARGETS):
        init_fn(conn)
        _INITIALIZED_TARGETS.add(cache_key)
    return conn
