from __future__ import annotations

import threading
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError

from app.db.database import DatabaseManager
from app.db.repositories import TaskRepository
from app.models.task import (
    EngineeringTask,
    LifecycleStatus,
    PatchArtifact,
    VerificationReport,
    WorktreeRecord,
)
from app.vgro.models import (
    RecoveryAttempt,
    RecoveryAttemptRequest,
    RecoveryAttemptStatus,
    VGRODecisionResult,
    VGROEvidence,
    VGROPolicy,
)


def _utc_datetime(value: Any) -> Any:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


@dataclass(frozen=True)
class ExperimentRun:
    experiment_id: str
    task_id: str
    name: str
    status: str
    metadata: dict[str, Any]
    evaluation_fingerprint: str
    created_at: datetime
    completed_at: datetime | None

    @classmethod
    def from_record(cls, record: Any) -> ExperimentRun:
        return cls(
            experiment_id=record.experiment_id,
            task_id=record.task_id,
            name=record.name,
            status=record.status,
            metadata=dict(record.experiment_metadata),
            evaluation_fingerprint=record.evaluation_fingerprint,
            created_at=_utc_datetime(record.created_at),
            completed_at=_utc_datetime(record.completed_at),
        )


@dataclass(frozen=True)
class ExecutionAttempt:
    execution_id: str
    task_id: str
    attempt_number: int
    worker_id: str
    status: str
    started_at: datetime
    heartbeat_at: datetime
    lease_expires_at: datetime
    finished_at: datetime | None
    failure_reason: str | None

    @classmethod
    def from_record(cls, record: Any) -> ExecutionAttempt:
        return cls(
            execution_id=record.execution_id,
            task_id=record.task_id,
            attempt_number=record.attempt_number,
            worker_id=record.worker_id,
            status=record.status,
            started_at=_utc_datetime(record.started_at),
            heartbeat_at=_utc_datetime(record.heartbeat_at),
            lease_expires_at=_utc_datetime(record.lease_expires_at),
            finished_at=_utc_datetime(record.finished_at),
            failure_reason=record.failure_reason,
        )


@dataclass(frozen=True)
class QueueClaim:
    task: EngineeringTask
    execution: ExecutionAttempt


_TRANSITIONS: dict[LifecycleStatus, set[LifecycleStatus]] = {
    LifecycleStatus.CREATED: {
        LifecycleStatus.WORKTREE_READY,
        LifecycleStatus.FAILED,
        LifecycleStatus.REJECTED,
    },
    LifecycleStatus.WORKTREE_READY: {
        LifecycleStatus.PATCH_GENERATED,
        LifecycleStatus.FAILED,
        LifecycleStatus.REJECTED,
    },
    LifecycleStatus.PATCH_GENERATED: {
        LifecycleStatus.PATCH_APPLIED,
        LifecycleStatus.FAILED,
    },
    LifecycleStatus.PATCH_APPLIED: {
        LifecycleStatus.VERIFYING,
        LifecycleStatus.FAILED,
    },
    LifecycleStatus.VERIFYING: {
        LifecycleStatus.VERIFIED,
        LifecycleStatus.FAILED,
        LifecycleStatus.INCOMPLETE,
        LifecycleStatus.BLOCKED,
    },
    LifecycleStatus.VERIFIED: set(),
    LifecycleStatus.FAILED: {
        LifecycleStatus.PATCH_APPLIED,
        LifecycleStatus.VERIFYING,
    },
    LifecycleStatus.INCOMPLETE: set(),
    LifecycleStatus.BLOCKED: set(),
    LifecycleStatus.REJECTED: set(),
    LifecycleStatus.HUMAN_REVIEW_REQUIRED: set(),
}


class TaskService:
    """Task/evidence facade with optional durable SQLAlchemy-backed storage."""

    def __init__(self, database: DatabaseManager | None = None, max_crash_retries: int = 2) -> None:
        self.database = database
        if not 0 <= max_crash_retries <= 5:
            raise ValueError("Queue crash retries must be between zero and five.")
        self.max_crash_retries = max_crash_retries
        self._tasks: dict[str, EngineeringTask] = {}
        self._worktrees: dict[str, WorktreeRecord] = {}
        self._patches: dict[str, PatchArtifact] = {}
        self._verification_reports: dict[str, VerificationReport] = {}
        self._vgro_decisions: dict[str, VGRODecisionResult] = {}
        self._patch_history: dict[str, list[PatchArtifact]] = {}
        self._verification_history: dict[str, list[VerificationReport]] = {}
        self._decision_history: dict[str, list[VGRODecisionResult]] = {}
        self._lock = threading.RLock()

    def create_task(
        self, title: str, description: str, repository_path: str, owner_id: str = "local"
    ) -> EngineeringTask:
        with self._lock:
            task = EngineeringTask(
                task_id=f"task-{uuid.uuid4().hex}",
                title=title,
                description=description,
                repository_path=repository_path,
                owner_id=owner_id,
            )
            if self.database is not None:
                with self.database.transaction() as session:
                    TaskRepository(session).create_task(task)
                return task.model_copy(deep=True)
            self._tasks[task.task_id] = task
            return task.model_copy(deep=True)

    def create_queued_task(
        self,
        title: str,
        description: str,
        repository_path: str,
        owner_id: str,
        priority: int,
        depends_on: list[str],
    ) -> EngineeringTask:
        if self.database is None:
            raise RuntimeError("Persistent task scheduling requires database storage.")
        task = EngineeringTask(
            task_id=f"task-{uuid.uuid4().hex}",
            title=title,
            description=description,
            repository_path=repository_path,
            owner_id=owner_id,
        )
        with self.database.transaction() as session:
            repository = TaskRepository(session)
            repository.create_task(task)
            return repository.enqueue_task(task.task_id, priority, depends_on)

    def claim_execution(
        self,
        task_id: str,
        worker_id: str,
        lease_seconds: int = 30,
        max_concurrency: int = 128,
        max_per_repository: int = 32,
    ) -> ExecutionAttempt | None:
        if self.database is None:
            raise RuntimeError("Execution leases require persistent database storage.")
        if lease_seconds < 1:
            raise ValueError("Execution lease duration must be positive.")
        try:
            with self.database.transaction() as session:
                record = TaskRepository(session).claim_execution(
                    task_id,
                    worker_id,
                    lease_seconds,
                    max_concurrency,
                    max_per_repository,
                    self.max_crash_retries,
                )
                return ExecutionAttempt.from_record(record) if record is not None else None
        except (IntegrityError, OperationalError):
            return None

    def enqueue_task(
        self,
        task_id: str,
        priority: int = 0,
        depends_on: list[str] | None = None,
        available_at: datetime | None = None,
    ) -> EngineeringTask:
        if self.database is None:
            raise RuntimeError("Persistent task scheduling requires database storage.")
        with self.database.transaction() as session:
            return TaskRepository(session).enqueue_task(
                task_id, priority, depends_on or [], available_at
            )

    def claim_next_execution(
        self,
        owner_id: str,
        worker_id: str,
        lease_seconds: int,
        max_concurrency: int,
        max_per_repository: int,
        worker_capacity: int = 1,
    ) -> QueueClaim | None:
        if self.database is None:
            raise RuntimeError("Persistent task scheduling requires database storage.")
        try:
            with self.database.transaction() as session:
                claimed = TaskRepository(session).claim_next_execution(
                    owner_id,
                    worker_id,
                    lease_seconds,
                    max_concurrency,
                    max_per_repository,
                    worker_capacity,
                    self.max_crash_retries,
                )
                if claimed is None:
                    return None
                task, record = claimed
                return QueueClaim(task, ExecutionAttempt.from_record(record))
        except (IntegrityError, OperationalError):
            return None

    def list_queue(
        self,
        owner_id: str,
        limit: int = 100,
        offset: int = 0,
        queue_state: str | None = None,
    ) -> list[EngineeringTask]:
        if self.database is None:
            return []
        with self.database.transaction() as session:
            return TaskRepository(session).list_queue(owner_id, limit, offset, queue_state)

    def request_cancellation(self, task_id: str, owner_id: str) -> EngineeringTask:
        if self.database is None:
            raise RuntimeError("Task cancellation requires persistent database storage.")
        with self.database.transaction() as session:
            return TaskRepository(session).request_cancellation(task_id, owner_id)

    def list_workers(self, owner_id: str) -> list[dict[str, Any]]:
        if self.database is None:
            return []
        with self.database.transaction() as session:
            return TaskRepository(session).list_workers(owner_id)

    def renew_execution(
        self, task_id: str, execution_id: str, worker_id: str, lease_seconds: int = 30
    ) -> bool:
        if self.database is None:
            raise RuntimeError("Execution leases require persistent database storage.")
        with self.database.transaction() as session:
            return TaskRepository(session).renew_execution(
                task_id, execution_id, worker_id, lease_seconds
            )

    def owns_execution(self, task_id: str, execution_id: str, worker_id: str) -> bool:
        if self.database is None:
            return False
        with self.database.transaction() as session:
            return TaskRepository(session).owns_execution(task_id, execution_id, worker_id)

    def finish_execution(
        self,
        task_id: str,
        execution_id: str,
        worker_id: str,
        status: str,
        failure_reason: str | None = None,
    ) -> bool:
        if self.database is None:
            raise RuntimeError("Execution leases require persistent database storage.")
        with self.database.transaction() as session:
            return TaskRepository(session).finish_execution(
                task_id, execution_id, worker_id, status, failure_reason
            )

    def recover_expired_executions(self) -> int:
        if self.database is None:
            return 0
        with self.database.transaction() as session:
            return TaskRepository(session).recover_expired_executions(self.max_crash_retries)

    def list_execution_attempts(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[ExecutionAttempt]:
        if self.database is None:
            self._require_task(task_id)
            return []
        with self.database.transaction() as session:
            repository = TaskRepository(session)
            self._require_task_db(repository, task_id)
            records = repository.list_execution_attempts(task_id, limit, offset)
            return [ExecutionAttempt.from_record(record) for record in records]

    def get_task(self, task_id: str) -> EngineeringTask:
        if self.database is not None:
            with self.database.transaction() as session:
                task = TaskRepository(session).get_task(task_id)
            if task is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            return task
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            return task.model_copy(deep=True)

    def update_task(self, task_id: str, **updates: object) -> EngineeringTask:
        if self.database is not None:
            with self.database.transaction() as session:
                current = TaskRepository(session).get_task(task_id)
                if current is None:
                    raise KeyError(f"Task '{task_id}' was not found.")
                normalized_updates = self._merge_metadata(current, updates)
                updated = current.model_copy(update=normalized_updates, deep=True)
                if (
                    updated.status != current.status
                    and updated.status not in _TRANSITIONS[current.status]
                ):
                    raise ValueError(
                        f"Invalid task transition: {current.status} -> {updated.status}."
                    )
                return TaskRepository(session).update_task(task_id, **normalized_updates)
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            normalized_updates = self._merge_metadata(task, updates)
            updated = task.model_copy(update=normalized_updates, deep=True)
            if updated.status != task.status and updated.status not in _TRANSITIONS[task.status]:
                raise ValueError(f"Invalid task transition: {task.status} -> {updated.status}.")
            self._tasks[task_id] = updated
            return updated.model_copy(deep=True)

    def update_task_for_execution(
        self, task_id: str, execution_id: str, worker_id: str, **updates: object
    ) -> EngineeringTask:
        if self.database is None:
            return self.update_task(task_id, **updates)
        with self.database.transaction() as session:
            repository = TaskRepository(session)
            current = repository.get_task(task_id)
            if current is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            normalized = self._merge_metadata(current, updates)
            updated = current.model_copy(update=normalized, deep=True)
            if (
                updated.status != current.status
                and updated.status not in _TRANSITIONS[current.status]
            ):
                raise ValueError(f"Invalid task transition: {current.status} -> {updated.status}.")
            return repository.update_task_for_execution(
                task_id, execution_id, worker_id, normalized
            )

    @staticmethod
    def _merge_metadata(task: EngineeringTask, updates: dict[str, object]) -> dict[str, object]:
        normalized = dict(updates)
        metadata = normalized.get("metadata")
        if isinstance(metadata, dict):
            normalized["metadata"] = {**task.metadata, **metadata}
        return normalized

    def store_worktree(self, task_id: str, record: WorktreeRecord) -> None:
        if self.database is not None:
            with self.database.transaction() as session:
                TaskRepository(session).store_worktree(task_id, record)
            return
        with self._lock:
            self._require_task(task_id)
            if record.task_id != task_id:
                raise ValueError("Worktree record belongs to a different task.")
            self._worktrees[task_id] = record.model_copy(deep=True)

    def get_worktree(self, task_id: str) -> WorktreeRecord:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                record = TaskRepository(session).get_worktree(task_id)
            if record is None:
                raise KeyError(f"Worktree for task '{task_id}' was not found.")
            return record
        with self._lock:
            self._require_task(task_id)
            record = self._worktrees.get(task_id)
            if record is None:
                raise KeyError(f"Worktree for task '{task_id}' was not found.")
            return record.model_copy(deep=True)

    def store_patch(self, task_id: str, patch: PatchArtifact) -> PatchArtifact:
        if self.database is not None:
            with self.database.transaction() as session:
                stored = TaskRepository(session).store_patch(task_id, patch)
            with self._lock:
                self._patches[task_id] = stored
            return stored.model_copy(deep=True)
        with self._lock:
            self._require_task(task_id)
            if patch.task_id != task_id:
                raise ValueError("Patch artifact belongs to a different task.")
            stored = patch.model_copy(
                update={"version": len(self._patch_history.get(task_id, [])) + 1},
                deep=True,
            )
            self._patches[task_id] = stored
            self._patch_history.setdefault(task_id, []).append(stored)
            return stored.model_copy(deep=True)

    def get_patch(self, task_id: str) -> PatchArtifact:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                patch = TaskRepository(session).get_patch(task_id)
            if patch is None:
                raise KeyError(f"Patch for task '{task_id}' was not found.")
            return patch
        with self._lock:
            self._require_task(task_id)
            patch = self._patches.get(task_id)
            if patch is None:
                raise KeyError(f"Patch for task '{task_id}' was not found.")
            return patch.model_copy(deep=True)

    def store_verification_report(
        self, task_id: str, report: VerificationReport
    ) -> VerificationReport:
        if self.database is not None:
            with self.database.transaction() as session:
                stored = TaskRepository(session).store_verification_report(task_id, report)
            with self._lock:
                self._verification_reports[task_id] = stored
            return stored.model_copy(deep=True)
        with self._lock:
            self._require_task(task_id)
            if report.task_id != task_id:
                raise ValueError("Verification report belongs to a different task.")
            self._verification_reports[task_id] = report.model_copy(deep=True)
            self._verification_history.setdefault(task_id, []).append(report.model_copy(deep=True))
            return report.model_copy(deep=True)

    def get_verification_report(self, task_id: str) -> VerificationReport:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                report = TaskRepository(session).get_verification_report(task_id)
            if report is None:
                raise KeyError(f"Verification report for task '{task_id}' was not found.")
            return report
        with self._lock:
            self._require_task(task_id)
            report = self._verification_reports.get(task_id)
            if report is None:
                raise KeyError(f"Verification report for task '{task_id}' was not found.")
            return report.model_copy(deep=True)

    def store_vgro_decision(self, task_id: str, decision: VGRODecisionResult) -> VGRODecisionResult:
        if self.database is not None:
            with self.database.transaction() as session:
                stored = TaskRepository(session).store_vgro_decision(task_id, decision)
            with self._lock:
                self._vgro_decisions[task_id] = stored
                self._decision_history.setdefault(task_id, []).append(stored)
            return stored.model_copy(deep=True)
        with self._lock:
            self._require_task(task_id)
            if decision.task_id != task_id:
                raise ValueError("VGRO decision belongs to a different task.")
            self._vgro_decisions[task_id] = decision.model_copy(deep=True)
            self._decision_history.setdefault(task_id, []).append(decision.model_copy(deep=True))
            return decision.model_copy(deep=True)

    def get_latest_vgro_decision(self, task_id: str) -> VGRODecisionResult:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                decision = TaskRepository(session).get_latest_vgro_decision(task_id)
            if decision is None:
                raise KeyError(f"VGRO decision for task '{task_id}' was not found.")
            return decision
        with self._lock:
            self._require_task(task_id)
            decision = self._vgro_decisions.get(task_id)
            if decision is None:
                raise KeyError(f"VGRO decision for task '{task_id}' was not found.")
            return decision.model_copy(deep=True)

    def all_tasks(self, owner_id: str | None = None) -> Iterable[EngineeringTask]:
        if self.database is not None:
            with self.database.transaction() as session:
                return TaskRepository(session).list_tasks(owner_id=owner_id)
        with self._lock:
            return [
                task.model_copy(deep=True)
                for task in self._tasks.values()
                if owner_id is None or task.owner_id == owner_id
            ]

    def list_patches(self, task_id: str, limit: int = 100, offset: int = 0) -> list[PatchArtifact]:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                return TaskRepository(session).list_patches(task_id, limit, offset)
        with self._lock:
            self._require_task(task_id)
            return [
                item.model_copy(deep=True)
                for item in self._patch_history.get(task_id, [])[offset : offset + limit]
            ]

    def list_verification_reports(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[VerificationReport]:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                return TaskRepository(session).list_verification_reports(task_id, limit, offset)
        with self._lock:
            self._require_task(task_id)
            return [
                item.model_copy(deep=True)
                for item in self._verification_history.get(task_id, [])[offset : offset + limit]
            ]

    def list_vgro_decisions(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[VGRODecisionResult]:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                return TaskRepository(session).list_vgro_decisions(task_id, limit, offset)
        with self._lock:
            self._require_task(task_id)
            return [
                item.model_copy(deep=True)
                for item in self._decision_history.get(task_id, [])[offset : offset + limit]
            ]

    def initialize_budget(self, task_id: str, policy: VGROPolicy) -> tuple[int, int]:
        if self.database is None:
            self._require_task(task_id)
            return (
                max(0, policy.max_retry_attempts),
                max(0, policy.max_repair_attempts),
            )
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            return repo.initialize_budget(
                task_id, policy.max_retry_attempts, policy.max_repair_attempts
            )

    def get_vgro_evidence(self, task_id: str, policy: VGROPolicy) -> VGROEvidence:
        if self.database is None:
            with self._lock:
                task = self._tasks.get(task_id)
                if task is None:
                    raise KeyError(f"Task '{task_id}' was not found.")
                retry_budget, repair_budget = self.get_budget(task_id, policy)
                return VGROEvidence(
                    task_id=task_id,
                    task=task.model_copy(deep=True),
                    worktree=self._worktrees.get(task_id),
                    patch=self._patches.get(task_id),
                    verification=self._verification_reports.get(task_id),
                    recovery_attempts=[],
                    remaining_retry_budget=retry_budget,
                    remaining_repair_budget=repair_budget,
                )
        with self.database.transaction() as session:
            repository = TaskRepository(session)
            task = repository.get_task(task_id)
            if task is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            retry_budget, repair_budget = repository.initialize_budget(
                task_id, policy.max_retry_attempts, policy.max_repair_attempts
            )
            return VGROEvidence(
                task_id=task_id,
                task=task,
                worktree=repository.get_worktree(task_id),
                patch=repository.get_patch(task_id),
                verification=repository.get_verification_report(task_id),
                recovery_attempts=repository.list_recovery_attempts(task_id),
                remaining_retry_budget=retry_budget,
                remaining_repair_budget=repair_budget,
            )

    def get_budget(self, task_id: str, policy: VGROPolicy) -> tuple[int, int]:
        if self.database is None:
            self._require_task(task_id)
            attempts = self.list_recovery_attempts(task_id)
            return (
                max(
                    0,
                    policy.max_retry_attempts
                    - sum(a.attempt_type.value == "RETRY" for a in attempts),
                ),
                max(
                    0,
                    policy.max_repair_attempts
                    - sum(a.attempt_type.value == "REPAIR" for a in attempts),
                ),
            )
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            return repo.initialize_budget(
                task_id, policy.max_retry_attempts, policy.max_repair_attempts
            )

    def record_recovery_attempt(
        self,
        request: RecoveryAttemptRequest,
        policy: VGROPolicy,
        max_attempts: int | None = None,
    ) -> RecoveryAttempt:
        if self.database is not None:
            try:
                with self.database.transaction() as session:
                    repo = TaskRepository(session)
                    self._require_task_db(repo, request.task_id)
                    return repo.record_recovery_attempt(
                        request,
                        policy.max_retry_attempts,
                        policy.max_repair_attempts,
                        max_attempts,
                    )
            except IntegrityError as exc:
                raise ValueError(
                    "A concurrent recovery request already reserved this authorization."
                ) from exc
            except OperationalError as exc:
                raise ValueError(
                    "A concurrent recovery transaction prevented budget reservation."
                ) from exc
        raise RuntimeError("Recovery attempts require persistent database storage.")

    def complete_recovery_attempt(
        self,
        task_id: str,
        attempt_id: str,
        result: RecoveryAttemptStatus,
        *,
        resulting_patch_id: str | None = None,
        verification_report_id: str | None = None,
        subsequent_decision_id: str | None = None,
        failure_reason: str | None = None,
    ) -> RecoveryAttempt:
        if self.database is None:
            raise RuntimeError("Recovery execution requires persistent database storage.")
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            return repo.complete_recovery_attempt(
                task_id,
                attempt_id,
                result,
                resulting_patch_id=resulting_patch_id,
                verification_report_id=verification_report_id,
                subsequent_decision_id=subsequent_decision_id,
                failure_reason=failure_reason,
            )

    def set_recovery_provider_identity(
        self, task_id: str, attempt_id: str, provider_id: str
    ) -> RecoveryAttempt:
        if self.database is None:
            raise RuntimeError("Recovery execution requires persistent database storage.")
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            return repo.set_recovery_provider_identity(task_id, attempt_id, provider_id)

    def abort_interrupted_recovery_attempts(self, older_than_seconds: int | None = None) -> int:
        if self.database is None:
            return 0
        started_before = (
            datetime.now(UTC) - timedelta(seconds=older_than_seconds)
            if older_than_seconds is not None
            else None
        )
        with self.database.transaction() as session:
            return TaskRepository(session).abort_interrupted_recovery_attempts(started_before)

    def link_recovery_decision(self, task_id: str, attempt_id: str, decision_id: str) -> None:
        if self.database is None:
            raise RuntimeError("Recovery execution requires persistent database storage.")
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            repo.link_recovery_decision(task_id, attempt_id, decision_id)

    def list_recovery_attempts(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[RecoveryAttempt]:
        if self.database is not None:
            with self.database.transaction() as session:
                self._require_task_db(TaskRepository(session), task_id)
                return TaskRepository(session).list_recovery_attempts(task_id, limit, offset)
        return []

    def create_experiment(
        self, task_id: str, name: str, metadata: dict[str, Any], fingerprint: str
    ) -> ExperimentRun:
        if self.database is None:
            raise RuntimeError("Experiment records require persistent database storage.")
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            row = repo.create_experiment(task_id, name, metadata, fingerprint)
            return ExperimentRun.from_record(row)

    def list_experiments(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[ExperimentRun]:
        if self.database is None:
            raise RuntimeError("Experiment records require persistent database storage.")
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            return [
                ExperimentRun.from_record(row)
                for row in repo.list_experiments(task_id, limit, offset)
            ]

    def get_experiment(self, task_id: str, experiment_id: str) -> ExperimentRun:
        if self.database is None:
            raise RuntimeError("Experiment records require persistent database storage.")
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            row = repo.get_experiment(experiment_id)
            if row is None or row.task_id != task_id:
                raise KeyError(f"Experiment '{experiment_id}' was not found.")
            return ExperimentRun.from_record(row)

    def update_experiment(self, task_id: str, experiment_id: str, status: str) -> ExperimentRun:
        if self.database is None:
            raise RuntimeError("Experiment records require persistent database storage.")
        with self.database.transaction() as session:
            repo = TaskRepository(session)
            self._require_task_db(repo, task_id)
            row = repo.get_experiment(experiment_id)
            if row is None or row.task_id != task_id:
                raise KeyError(f"Experiment '{experiment_id}' was not found.")
            return ExperimentRun.from_record(repo.update_experiment(experiment_id, status))

    def _require_task(self, task_id: str) -> None:
        if task_id not in self._tasks:
            raise KeyError(f"Task '{task_id}' was not found.")

    @staticmethod
    def _require_task_db(repository: TaskRepository, task_id: str) -> None:
        if repository.get_task(task_id) is None:
            raise KeyError(f"Task '{task_id}' was not found.")
