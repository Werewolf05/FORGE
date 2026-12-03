from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url

from app.db.migrations import run_migrations


class Database:
    def __init__(self, url: str) -> None:
        parsed_url = make_url(url)
        database_path = parsed_url.database
        if (
            parsed_url.get_backend_name() == "sqlite"
            and database_path is not None
            and database_path != ":memory:"
        ):
            Path(database_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False} if parsed_url.get_backend_name() == "sqlite" else {}
        self.engine: Engine = create_engine(url, future=True, connect_args=connect_args)
        if parsed_url.get_backend_name() == "sqlite":
            event.listen(self.engine, "connect", self._enable_sqlite_foreign_keys)
        run_migrations(self.engine)

    @staticmethod
    def _enable_sqlite_foreign_keys(connection: object, record: object) -> None:
        cursor = connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    def dispose(self) -> None:
        self.engine.dispose()
