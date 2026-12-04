from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Base


class DatabaseManager:
    """Owns the engine, migrations, and transaction-scoped SQLAlchemy sessions."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url: str = (
            database_url or os.getenv("ASEP_DATABASE_URL") or "sqlite:///./asep.db"
        )
        self.engine = create_engine(
            self.database_url,
            future=True,
            pool_pre_ping=True,
            **(
                {"pool_size": 5, "max_overflow": 10, "pool_timeout": 30}
                if self.database_url.startswith(("postgresql://", "postgresql+"))
                else {}
            ),
            connect_args={"check_same_thread": False, "timeout": 30}
            if self.database_url.startswith("sqlite")
            else {},
        )
        if self.database_url.startswith("sqlite"):
            event.listen(self.engine, "connect", self._enable_sqlite_foreign_keys)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            expire_on_commit=False,
        )

    @staticmethod
    def _enable_sqlite_foreign_keys(connection: Any, _: Any) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    def init_db(self) -> None:
        if self.engine.dialect.name == "postgresql":
            self._init_postgresql()
            return
        if self.engine.dialect.name != "sqlite":
            raise RuntimeError("ASEP supports SQLite and PostgreSQL database URLs.")
        url = make_url(self.database_url)
        database = url.database
        database_path = None
        if database and database != ":memory:" and not database.startswith("file:"):
            database_path = Path(database).expanduser().resolve()
            database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

        migrations_dir = Path(__file__).resolve().parents[2] / "migrations"
        with self.engine.connect() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            applied = set(
                connection.execute(text("SELECT version FROM schema_migrations")).scalars().all()
            )
            tables = set(inspect(connection).get_table_names())
            if not applied and "tasks" in tables:
                # Databases initialized by the earlier metadata.create_all build are baseline v1.
                connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (1, CURRENT_TIMESTAMP)"
                    )
                )
                connection.commit()
                applied.add(1)

        for migration_path in sorted(migrations_dir.glob("[0-9][0-9][0-9]_*.sql")):
            version = int(migration_path.name.split("_", maxsplit=1)[0])
            if version in applied:
                continue
            statements = [
                statement.strip()
                for statement in migration_path.read_text(encoding="utf-8").split(";")
                if statement.strip()
            ]
            with self.engine.connect() as connection:
                if version == 2:
                    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
                    connection.commit()
                try:
                    with connection.begin():
                        for statement in statements:
                            connection.exec_driver_sql(statement)
                        if version == 2:
                            violations = connection.exec_driver_sql(
                                "PRAGMA foreign_key_check"
                            ).all()
                            if violations:
                                raise RuntimeError(
                                    f"Migration would leave foreign-key violations: {violations}"
                                )
                        connection.execute(
                            text(
                                "INSERT INTO schema_migrations(version, applied_at) "
                                "VALUES (:version, CURRENT_TIMESTAMP)"
                            ),
                            {"version": version},
                        )
                finally:
                    if version == 2:
                        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                        connection.commit()
        if database_path is not None and database_path.exists():
            database_path.chmod(0o600)

    def _init_postgresql(self) -> None:
        """Create missing tables and record the current schema baseline."""
        if inspect(self.engine).has_table("tasks"):
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                    "owner_id VARCHAR(128) NOT NULL DEFAULT 'local'"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                    "queue_state VARCHAR(32) NOT NULL DEFAULT 'QUEUED'"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                    "queue_priority INTEGER NOT NULL DEFAULT 0"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                    "cancellation_requested BOOLEAN NOT NULL DEFAULT FALSE"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                    "available_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP"
                )
        Base.metadata.create_all(self.engine)
        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL)"
            )
            current = int(
                connection.execute(
                    text("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
                ).scalar_one()
            )
            if current < 8:
                connection.exec_driver_sql(
                    """
                    UPDATE tasks
                    SET queue_state = CASE
                        WHEN status = 'VERIFIED' THEN 'COMPLETED'
                        WHEN status IN (
                            'FAILED', 'REJECTED', 'INCOMPLETE', 'BLOCKED',
                            'HUMAN_REVIEW_REQUIRED'
                        ) THEN 'FAILED'
                        WHEN task_id IN (
                            SELECT task_id FROM execution_attempts WHERE status = 'RUNNING'
                        ) THEN 'RUNNING'
                        ELSE 'QUEUED'
                    END
                    """
                )
            if current < 8:
                connection.execute(
                    text(
                        "INSERT INTO schema_migrations(version, applied_at) "
                        "VALUES (8, CURRENT_TIMESTAMP) ON CONFLICT (version) DO NOTHING"
                    )
                )

    def health_check(self) -> bool:
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        session = self.session_factory()
        try:
            with session.begin():
                yield session
        finally:
            session.close()

    def session(self) -> Session:
        """Create a session for callers that manage its context explicitly."""
        return self.session_factory()

    def close(self) -> None:
        self.engine.dispose()

    @classmethod
    def from_env(cls) -> DatabaseManager:
        url_file = os.getenv("ASEP_DATABASE_URL_FILE")
        database_url = (
            Path(url_file).read_text(encoding="utf-8").strip()
            if url_file
            else os.getenv("ASEP_DATABASE_URL")
        )
        return cls(database_url)
