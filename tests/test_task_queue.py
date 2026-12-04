from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import update

from app.db.database import DatabaseManager
from app.db.models import ExecutionAttemptRecord, TaskRecord
from app.services.task_service import TaskService


def _service(path: Path) -> tuple[DatabaseManager, TaskService]:
    database = DatabaseManager(f"sqlite:///{path}")
    database.init_db()
    return database, TaskService(database)


def test_priority_dependencies_and_repository_concurrency(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "queue.db")
    dependency = service.create_queued_task(
        "dependency", "complete first", "/repo-a", "alice", 0, []
    )
    dependent = service.create_queued_task(
        "dependent", "wait for dependency", "/repo-a", "alice", 20, [dependency.task_id]
    )
    lower_priority = service.create_queued_task(
        "other repository", "run independently", "/repo-b", "alice", 10, []
    )

    try:
        first = service.claim_next_execution("alice", "worker-a", 30, 2, 1)
        assert first is not None
        assert first.task.task_id == lower_priority.task_id

        second = service.claim_next_execution("alice", "worker-b", 30, 2, 1)
        assert second is not None
        assert second.task.task_id == dependency.task_id
        assert service.claim_next_execution("alice", "worker-c", 30, 2, 1) is None

        assert service.finish_execution(
            dependency.task_id,
            second.execution.execution_id,
            "worker-b",
            "COMPLETED",
        )
        third = service.claim_next_execution("alice", "worker-c", 30, 2, 1)
        assert third is not None
        assert third.task.task_id == dependent.task_id
    finally:
        database.close()


def test_queue_claim_is_single_winner_and_respects_scheduled_time(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "concurrent-queue.db")
    scheduled = service.create_queued_task("later", "not yet", "/repo", "alice", 100, [])
    with database.transaction() as session:
        session.execute(
            update(TaskRecord)
            .where(TaskRecord.task_id == scheduled.task_id)
            .values(available_at=datetime.now(UTC) + timedelta(hours=1))
        )
    available = service.create_queued_task("now", "ready", "/repo", "alice", 1, [])

    try:
        assert (
            service.claim_next_execution("alice", "worker-a", 30, 1, 1).task.task_id
            == available.task_id
        )
        service.finish_execution(
            available.task_id,
            service.list_execution_attempts(available.task_id)[0].execution_id,
            "worker-a",
            "COMPLETED",
        )
        assert service.claim_next_execution("alice", "worker-b", 30, 1, 1) is None
    finally:
        database.close()


def test_competing_workers_cannot_claim_same_queued_task(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "race.db")
    task = service.create_queued_task("race", "single claim", "/repo", "alice", 0, [])

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda worker: service.claim_next_execution("alice", worker, 30, 2, 2),
                    ("worker-a", "worker-b"),
                )
            )
        claims = [claim for claim in results if claim is not None]
        assert len(claims) == 1
        assert claims[0].task.task_id == task.task_id
    finally:
        database.close()


def test_worker_capacity_and_global_concurrency_limits(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "capacity.db")
    task_a = service.create_queued_task("alice", "task a", "/repo-a", "alice", 0, [])
    service.create_queued_task("bob", "task b", "/repo-b", "bob", 0, [])
    try:
        first = service.claim_next_execution("alice", "worker-a", 30, 2, 1, 1)
        assert first is not None and first.task.task_id == task_a.task_id
        assert service.claim_next_execution("alice", "worker-a", 30, 2, 1, 1) is None
        assert service.claim_next_execution("bob", "worker-b", 30, 2, 1, 1) is not None
    finally:
        database.close()


def test_cancellation_fences_running_worker_and_hides_other_owner_tasks(
    tmp_path: Path,
) -> None:
    database, service = _service(tmp_path / "cancel.db")
    task = service.create_queued_task("cancel", "fenced", "/repo", "alice", 0, [])
    claim = service.claim_next_execution("alice", "worker-a", 30, 1, 1)
    assert claim is not None

    try:
        cancelled = service.request_cancellation(task.task_id, "alice")
        assert cancelled.queue_state == "CANCEL_REQUESTED"
        assert not service.owns_execution(task.task_id, claim.execution.execution_id, "worker-a")
        assert not service.renew_execution(task.task_id, claim.execution.execution_id, "worker-a")
        assert service.finish_execution(
            task.task_id, claim.execution.execution_id, "worker-a", "FAILED"
        )
        assert service.get_task(task.task_id).queue_state == "CANCELLED"
        assert service.list_queue("bob") == []
    finally:
        database.close()


def test_cancelling_queued_task_prevents_claim(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "queued-cancel.db")
    task = service.create_queued_task("cancel", "not run", "/repo", "alice", 0, [])
    try:
        assert service.request_cancellation(task.task_id, "alice").queue_state == "CANCELLED"
        assert service.claim_next_execution("alice", "worker", 30, 1, 1) is None
    finally:
        database.close()


def test_worker_crash_retries_are_cooldown_limited_and_bounded(tmp_path: Path) -> None:
    database, service = _service(tmp_path / "crash-retry.db")
    task = service.create_queued_task("crash", "retry budget", "/repo", "alice", 0, [])

    try:
        for attempt_number in range(1, 4):
            lease = service.claim_execution(task.task_id, f"worker-{attempt_number}")
            assert lease is not None
            with database.transaction() as session:
                session.execute(
                    update(ExecutionAttemptRecord)
                    .where(ExecutionAttemptRecord.execution_id == lease.execution_id)
                    .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
                )
            service.recover_expired_executions()
            refreshed = service.get_task(task.task_id)
            if attempt_number < 3:
                assert refreshed.queue_state == "QUEUED"
                assert (
                    service.claim_next_execution(
                        "alice", f"queue-worker-{attempt_number}", 30, 1, 1
                    )
                    is None
                )
            else:
                assert refreshed.queue_state == "FAILED"

        assert service.claim_execution(task.task_id, "exhausted-worker") is None
    finally:
        database.close()
