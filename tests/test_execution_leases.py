from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import update

from app.db.database import DatabaseManager
from app.db.models import ExecutionAttemptRecord
from app.services.task_service import TaskService


def _service(path: Path) -> tuple[DatabaseManager, TaskService]:
    database = DatabaseManager(f"sqlite:///{path}")
    database.init_db()
    return database, TaskService(database)


def test_only_one_worker_claims_a_task(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "claims.db")
    task = service.create_task("task", "description", "/repo")

    def claim(worker: str) -> str | None:
        lease = service.claim_execution(task.task_id, worker)
        return lease.execution_id if lease else None

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(claim, ("worker-a", "worker-b")))
        assert sum(result is not None for result in results) == 1
    finally:
        database.close()


def test_expired_execution_is_abandoned_and_reclaimed(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "expiry.db")
    task = service.create_task("task", "description", "/repo")
    first = service.claim_execution(task.task_id, "worker-a", lease_seconds=30)
    assert first is not None
    with database.transaction() as session:
        session.execute(
            update(ExecutionAttemptRecord)
            .where(ExecutionAttemptRecord.execution_id == first.execution_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    try:
        second = service.claim_execution(task.task_id, "worker-b")
        assert second is not None
        assert second.attempt_number == 2
        assert not service.owns_execution(task.task_id, first.execution_id, "worker-a")
        with database.transaction() as session:
            record = session.get(ExecutionAttemptRecord, first.execution_id)
            assert record is not None and record.status == "ABANDONED"
    finally:
        database.close()


def test_restart_recovers_expired_worker_and_rejects_stale_finish(tmp_path: Path) -> None:
    path = tmp_path / "restart.db"
    first_database, first_service = _service(path)
    task = first_service.create_task("task", "description", "/repo")
    lease = first_service.claim_execution(task.task_id, "old-worker", lease_seconds=30)
    assert lease is not None
    with first_database.transaction() as session:
        session.execute(
            update(ExecutionAttemptRecord)
            .where(ExecutionAttemptRecord.execution_id == lease.execution_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    first_database.close()

    restarted_database, restarted_service = _service(path)
    try:
        assert restarted_service.recover_expired_executions() == 1
        assert not restarted_service.finish_execution(
            task.task_id, lease.execution_id, "old-worker", "COMPLETED"
        )
        new_lease = restarted_service.claim_execution(task.task_id, "new-worker")
        assert new_lease is not None and new_lease.attempt_number == 2
    finally:
        restarted_database.close()


def test_active_duplicate_attempt_is_rejected_and_heartbeat_renews(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "heartbeat.db")
    task = service.create_task("task", "description", "/repo")
    lease = service.claim_execution(task.task_id, "worker-a", lease_seconds=30)
    assert lease is not None
    try:
        assert service.claim_execution(task.task_id, "worker-b") is None
        assert service.renew_execution(task.task_id, lease.execution_id, "worker-a")
        assert service.finish_execution(
            task.task_id, lease.execution_id, "worker-a", "COMPLETED"
        )
    finally:
        database.close()
