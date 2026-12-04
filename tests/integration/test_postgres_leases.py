from __future__ import annotations

import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.db.database import DatabaseManager
from app.services.task_service import TaskService

POSTGRES_URL = os.getenv("ASEP_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="Set ASEP_TEST_POSTGRES_URL to run PostgreSQL integration tests.",
)


def test_postgresql_schema_health_and_concurrent_claim() -> None:
    assert POSTGRES_URL is not None
    database = DatabaseManager(POSTGRES_URL)
    database.init_db()
    service = TaskService(database)
    task = service.create_task("Postgres lease test", "Integration test", "/repo")

    def claim(worker_id: str) -> str | None:
        lease = service.claim_execution(task.task_id, worker_id)
        return lease.execution_id if lease is not None else None

    try:
        assert database.health_check()
        with database.transaction() as session:
            versions = (
                session.execute(text("SELECT version FROM schema_migrations ORDER BY version"))
                .scalars()
                .all()
            )
            assert versions[-1] == 8
        worker_ids = [f"pg-worker-{uuid.uuid4().hex}" for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(claim, worker_ids))
        assert sum(result is not None for result in results) == 1
        winner_index = next(index for index, result in enumerate(results) if result is not None)
        winner = results[winner_index]
        assert winner is not None
        assert service.finish_execution(task.task_id, winner, worker_ids[winner_index], "COMPLETED")
    finally:
        database.close()


def test_postgresql_existing_schema_adds_owner_column_idempotently() -> None:
    assert POSTGRES_URL is not None
    admin = create_engine(POSTGRES_URL)
    schema = f"asep_migration_test_{uuid.uuid4().hex}"
    database: DatabaseManager | None = None
    try:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        url = make_url(POSTGRES_URL).update_query_dict({"options": f"-csearch_path={schema}"})
        database = DatabaseManager(url.render_as_string(hide_password=False))
        with database.engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE tasks ("
                "task_id VARCHAR(64) PRIMARY KEY NOT NULL, "
                "title VARCHAR(255) NOT NULL, "
                "description TEXT NOT NULL, "
                "repository_path VARCHAR(1024) NOT NULL, "
                "status VARCHAR(64) NOT NULL DEFAULT 'CREATED', "
                "worktree_path VARCHAR(1024), "
                "base_commit_sha VARCHAR(128), "
                "created_at TIMESTAMP WITH TIME ZONE NOT NULL, "
                "\"metadata\" JSON NOT NULL DEFAULT '{}'"
                ")"
            )
        database.init_db()
        database.init_db()
        columns = {column["name"] for column in inspect(database.engine).get_columns("tasks")}
        assert "owner_id" in columns
        with database.transaction() as session:
            assert (
                session.execute(text("SELECT MAX(version) FROM schema_migrations")).scalar_one()
                == 8
            )
    finally:
        if database is not None:
            database.close()
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()


def test_postgresql_queue_serializes_concurrent_claims() -> None:
    assert POSTGRES_URL is not None
    database = DatabaseManager(POSTGRES_URL)
    database.init_db()
    service = TaskService(database)
    owner = f"pg-queue-{uuid.uuid4().hex}"
    task = service.create_queued_task("Queue claim", "Concurrent queue", "/repo", owner, 10, [])

    def claim(worker_id: str) -> str | None:
        result = service.claim_next_execution(owner, worker_id, 30, 1, 1)
        return result.task.task_id if result else None

    try:
        worker_ids = [f"pg-queue-worker-{uuid.uuid4().hex}" for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(claim, worker_ids))
        assert results.count(task.task_id) == 1
        assert results.count(None) == 1
    finally:
        database.close()
