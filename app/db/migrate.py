from __future__ import annotations

from sqlalchemy import text

from app.db.database import DatabaseManager


def main() -> None:
    database = DatabaseManager.from_env()
    try:
        database.init_db()
        with database.transaction() as session:
            version = session.execute(
                text("SELECT MAX(version) FROM schema_migrations")
            ).scalar_one()
        print(f"Database schema is at migration {version}.")
    finally:
        database.close()


if __name__ == "__main__":
    main()
