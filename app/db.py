"""Database engine setup and the versioned, idempotent SQL migration runner."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from .models import Base

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATION_LOCK_KEY = 724153001


def create_db_engine(database_url: str | URL) -> Engine:
    parsed = database_url if isinstance(database_url, URL) else make_url(database_url)
    if parsed.get_backend_name() == "sqlite":
        kwargs: dict[str, object] = {
            "connect_args": {"check_same_thread": False},
        }
        if not parsed.database or parsed.database == ":memory:":
            kwargs["poolclass"] = StaticPool
        return create_engine(parsed, **kwargs)
    return create_engine(parsed, pool_pre_ping=True)


def split_sql_statements(sql: str) -> list[str]:
    """Split a migration file into statements.

    Migration files contain no semicolons inside string literals or functions;
    keep it that way, or extend this splitter before adding such statements.
    """
    lines: list[str] = []
    for line in sql.splitlines():
        if line.strip().startswith("--"):
            continue
        lines.append(line)
    return [statement.strip() for statement in "\n".join(lines).split(";") if statement.strip()]


def _apply_migrations(engine: Engine, files: list[Path]) -> list[str]:
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version VARCHAR(255) PRIMARY KEY, "
            "applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
    with engine.connect() as conn:
        applied = {row[0] for row in conn.exec_driver_sql("SELECT version FROM schema_migrations")}

    applied_now: list[str] = []
    for migration_file in files:
        if migration_file.name in applied:
            continue
        statements = split_sql_statements(migration_file.read_text(encoding="utf-8"))
        with engine.begin() as conn:
            for statement in statements:
                conn.exec_driver_sql(statement)
            conn.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                {"version": migration_file.name},
            )
        applied_now.append(migration_file.name)
    return applied_now


def run_migrations(engine: Engine, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending *.sql migrations once, guarded by a Postgres advisory lock."""
    files = sorted(migrations_dir.glob("*.sql"))
    with engine.connect() as lock_conn:
        lock_conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": MIGRATION_LOCK_KEY})
        lock_conn.commit()
        try:
            return _apply_migrations(engine, files)
        finally:
            try:
                lock_conn.rollback()
                lock_conn.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": MIGRATION_LOCK_KEY}
                )
                lock_conn.commit()
            except Exception:  # noqa: BLE001 - closing the connection releases the lock
                lock_conn.invalidate()


def init_database(
    engine: Engine,
    *,
    deadline: float | None = None,
    timeout_seconds: float = 120.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Wait for the database, then apply migrations (or create tables in SQLite)."""
    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(engine)
        return

    deadline_at = deadline if deadline is not None else clock() + timeout_seconds
    delay = 1.0
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            break
        except SQLAlchemyError as exc:
            remaining = deadline_at - clock()
            if remaining <= 0:
                raise
            wait_for = min(delay, remaining)
            logger.warning(
                "Database not ready (%s); retrying in %.1fs", type(exc).__name__, wait_for
            )
            sleep(wait_for)
            delay = min(delay * 2, 10.0)

    run_migrations(engine)
