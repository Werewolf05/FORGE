from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased, selectinload

from app.db.models import (
    ExecutionAttemptRecord,
    ExperimentRunRecord,
    PatchArtifactRecord,
    QueueLockRecord,
    RecoveryAttemptRecord,
    TaskBudgetRecord,
    TaskDependencyRecord,
    TaskRecord,
    VerificationCheckRecord,
    VerificationReportRecord,
    VGRODecisionRecord,
    WorkerRecord,
    WorktreeRecordDb,
)
from app.models.task import (
    CheckStatus,
    EngineeringTask,
    FailureClassification,
    FileChange,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    VerificationCheck,
    VerificationReport,
    WorktreeRecord,
)
from app.vgro.models import (
    RecoveryAttempt,
    RecoveryAttemptRequest,
    RecoveryAttemptStatus,
    VGROAttemptType,
    VGRODecision,
    VGRODecisionResult,
    VGROReason,
    VGROReasonCode,
)


def _utc_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class TaskRepository:
    """Persistence operations within a caller-owned transaction."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def claim_execution(
        self,
        task_id: str,
        worker_id: str,
        lease_seconds: int,
        max_concurrency: int = 128,
        max_per_repository: int = 32,
        max_crash_retries: int = 2,
    ) -> ExecutionAttemptRecord | None:
        now = datetime.now(UTC)
        self._lock_queue()
        task = self.session.execute(
            select(TaskRecord).where(TaskRecord.task_id == task_id).with_for_update()
        ).scalar_one_or_none()
        if task is None:
            raise KeyError(f"Task '{task_id}' was not found.")
        if task.cancellation_requested or task.queue_state in {"CANCELLED", "FAILED", "COMPLETED"}:
            return None

        active = self.session.execute(
            select(ExecutionAttemptRecord)
            .where(
                ExecutionAttemptRecord.task_id == task_id,
                ExecutionAttemptRecord.status == "RUNNING",
            )
            .with_for_update()
        ).scalar_one_or_none()
        if active is not None:
            if _utc_datetime(active.lease_expires_at) > now:
                return None
            active.status = "ABANDONED"
            active.finished_at = now
            active.failure_reason = "Execution lease expired."
            if task.status == "CREATED" and active.attempt_number <= max_crash_retries:
                task.queue_state = "QUEUED"
                task.available_at = now + timedelta(
                    seconds=min(5 * (2 ** max(active.attempt_number - 1, 0)), 300)
                )
            else:
                task.queue_state = "FAILED"
            self.session.flush()
        if task.queue_state not in {"QUEUED", "WAITING_DEPENDENCY", "CLAIMED"}:
            return None
        active_count = self.session.scalar(
            select(func.count())
            .select_from(ExecutionAttemptRecord)
            .where(
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at > now,
            )
        )
        repository_active = self.session.scalar(
            select(func.count())
            .select_from(ExecutionAttemptRecord)
            .join(TaskRecord, TaskRecord.task_id == ExecutionAttemptRecord.task_id)
            .where(
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at > now,
                TaskRecord.repository_path == task.repository_path,
            )
        )
        if (
            int(active_count or 0) >= max_concurrency
            or int(repository_active or 0) >= max_per_repository
        ):
            return None

        attempt_number = (
            int(
                self.session.scalar(
                    select(func.max(ExecutionAttemptRecord.attempt_number)).where(
                        ExecutionAttemptRecord.task_id == task_id
                    )
                )
                or 0
            )
            + 1
        )
        record = ExecutionAttemptRecord(
            execution_id=f"execution-{uuid.uuid4().hex}",
            task_id=task_id,
            attempt_number=attempt_number,
            worker_id=worker_id,
            status="RUNNING",
            started_at=now,
            heartbeat_at=now,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
        )
        self.session.add(record)
        task.queue_state = "RUNNING"
        self.session.flush()
        return record

    def enqueue_task(
        self,
        task_id: str,
        priority: int,
        depends_on: list[str],
        available_at: datetime | None = None,
    ) -> EngineeringTask:
        task = self.session.execute(
            select(TaskRecord).where(TaskRecord.task_id == task_id).with_for_update()
        ).scalar_one_or_none()
        if task is None:
            raise KeyError(f"Task '{task_id}' was not found.")
        if task.queue_state != "QUEUED":
            raise ValueError("Only queued tasks can be scheduled.")
        for dependency_id in set(depends_on):
            dependency = self.session.get(TaskRecord, dependency_id)
            if dependency is None:
                raise KeyError(f"Dependency task '{dependency_id}' was not found.")
            if dependency.owner_id != task.owner_id:
                raise KeyError(f"Dependency task '{dependency_id}' was not found.")
            if dependency_id == task_id:
                raise ValueError("A task cannot depend on itself.")
            self.session.add(
                TaskDependencyRecord(task_id=task_id, depends_on_task_id=dependency_id)
            )
        task.queue_priority = priority
        if available_at is not None:
            task.available_at = available_at
        task.queue_state = "WAITING_DEPENDENCY" if depends_on else "QUEUED"
        self.session.flush()
        return self._to_task(task)

    def claim_next_execution(
        self,
        owner_id: str,
        worker_id: str,
        lease_seconds: int,
        max_concurrency: int,
        max_per_repository: int,
        worker_capacity: int = 1,
        max_crash_retries: int = 2,
    ) -> tuple[EngineeringTask, ExecutionAttemptRecord] | None:
        now = datetime.now(UTC)
        self._lock_queue()
        self.recover_expired_executions(max_crash_retries)
        worker = self.session.get(WorkerRecord, worker_id)
        if worker is None:
            worker = WorkerRecord(worker_id=worker_id, owner_id=owner_id, capacity=1)
            self.session.add(worker)
        elif worker.owner_id != owner_id:
            raise ValueError("Worker identity belongs to another owner.")
        worker.active = True
        worker.last_heartbeat_at = now
        if max_concurrency < 1 or max_per_repository < 1 or worker_capacity < 1:
            raise ValueError("Concurrency limits must be positive.")
        worker.capacity = worker_capacity
        worker_active = self.session.scalar(
            select(func.count())
            .select_from(ExecutionAttemptRecord)
            .where(
                ExecutionAttemptRecord.worker_id == worker_id,
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at > now,
            )
        )
        if int(worker_active or 0) >= worker_capacity:
            return None
        active = (
            select(func.count())
            .select_from(ExecutionAttemptRecord)
            .join(TaskRecord, TaskRecord.task_id == ExecutionAttemptRecord.task_id)
            .where(
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at > now,
            )
        )
        if int(self.session.scalar(active) or 0) >= max_concurrency:
            return None

        parent_task = aliased(TaskRecord)
        failed_parent = aliased(TaskRecord)
        self.session.execute(
            update(TaskRecord)
            .where(
                TaskRecord.owner_id == owner_id,
                TaskRecord.queue_state.in_(("QUEUED", "WAITING_DEPENDENCY")),
                select(TaskDependencyRecord.id)
                .join(
                    failed_parent,
                    failed_parent.task_id == TaskDependencyRecord.depends_on_task_id,
                )
                .where(
                    TaskDependencyRecord.task_id == TaskRecord.task_id,
                    failed_parent.queue_state.in_(("FAILED", "CANCELLED")),
                )
                .exists(),
            )
            .values(queue_state="FAILED")
        )
        candidates = (
            select(TaskRecord)
            .where(
                TaskRecord.owner_id == owner_id,
                TaskRecord.queue_state.in_(("QUEUED", "WAITING_DEPENDENCY")),
                TaskRecord.cancellation_requested.is_(False),
                TaskRecord.available_at <= now,
                ~select(TaskDependencyRecord.id)
                .join(parent_task, parent_task.task_id == TaskDependencyRecord.depends_on_task_id)
                .where(
                    TaskDependencyRecord.task_id == TaskRecord.task_id,
                    parent_task.queue_state != "COMPLETED",
                )
                .exists(),
            )
            .order_by(TaskRecord.queue_priority.desc(), TaskRecord.created_at, TaskRecord.task_id)
            .with_for_update(skip_locked=self.session.get_bind().dialect.name == "postgresql")
        )
        for task in self.session.execute(candidates).scalars():
            repo_active = self.session.scalar(
                select(func.count())
                .select_from(ExecutionAttemptRecord)
                .join(TaskRecord, TaskRecord.task_id == ExecutionAttemptRecord.task_id)
                .where(
                    ExecutionAttemptRecord.status == "RUNNING",
                    TaskRecord.repository_path == task.repository_path,
                    ExecutionAttemptRecord.lease_expires_at > now,
                )
            )
            if int(repo_active or 0) >= max_per_repository:
                continue
            claimed = self.session.execute(
                update(TaskRecord)
                .where(
                    TaskRecord.task_id == task.task_id,
                    TaskRecord.queue_state.in_(("QUEUED", "WAITING_DEPENDENCY")),
                    TaskRecord.cancellation_requested.is_(False),
                )
                .values(queue_state="CLAIMED")
                .returning(TaskRecord.task_id)
            ).scalar_one_or_none()
            if claimed is None:
                continue
            attempt = self.claim_execution(
                task.task_id,
                worker_id,
                lease_seconds,
                max_concurrency,
                max_per_repository,
                max_crash_retries,
            )
            if attempt is not None:
                return self._to_task(task), attempt
        return None

    def list_queue(
        self, owner_id: str, limit: int, offset: int, queue_state: str | None = None
    ) -> list[EngineeringTask]:
        statement = select(TaskRecord).where(TaskRecord.owner_id == owner_id)
        if queue_state:
            statement = statement.where(TaskRecord.queue_state == queue_state)
        rows = self.session.execute(
            statement.order_by(TaskRecord.queue_priority.desc(), TaskRecord.created_at)
            .limit(limit)
            .offset(offset)
        ).scalars()
        return [self._to_task(row) for row in rows]

    def request_cancellation(self, task_id: str, owner_id: str) -> EngineeringTask:
        task = self.session.execute(
            select(TaskRecord)
            .where(TaskRecord.task_id == task_id, TaskRecord.owner_id == owner_id)
            .with_for_update()
        ).scalar_one_or_none()
        if task is None:
            raise KeyError(f"Task '{task_id}' was not found.")
        if task.queue_state in {"COMPLETED", "FAILED", "CANCELLED"}:
            return self._to_task(task)
        if task.queue_state in {"RUNNING", "CANCEL_REQUESTED"}:
            task.cancellation_requested = True
            task.queue_state = "CANCEL_REQUESTED"
        else:
            task.cancellation_requested = True
            task.queue_state = "CANCELLED"
        self.session.flush()
        return self._to_task(task)

    def list_workers(self, owner_id: str, stale_after_seconds: int = 60) -> list[dict[str, Any]]:
        threshold = datetime.now(UTC) - timedelta(seconds=stale_after_seconds)
        workers = self.session.execute(
            select(WorkerRecord)
            .where(WorkerRecord.owner_id == owner_id)
            .order_by(WorkerRecord.worker_id)
        ).scalars()
        return [
            {
                "worker_id": worker.worker_id,
                "capacity": worker.capacity,
                "active": worker.active and _utc_datetime(worker.last_heartbeat_at) >= threshold,
                "last_heartbeat_at": _utc_datetime(worker.last_heartbeat_at),
            }
            for worker in workers
        ]

    def renew_execution(
        self, task_id: str, execution_id: str, worker_id: str, lease_seconds: int
    ) -> bool:
        now = datetime.now(UTC)
        result = self.session.execute(
            update(ExecutionAttemptRecord)
            .where(
                ExecutionAttemptRecord.execution_id == execution_id,
                ExecutionAttemptRecord.task_id == task_id,
                ExecutionAttemptRecord.worker_id == worker_id,
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at > now,
                ExecutionAttemptRecord.task.has(TaskRecord.cancellation_requested.is_(False)),
            )
            .values(
                heartbeat_at=now,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
            )
            .returning(ExecutionAttemptRecord.execution_id)
        )
        renewed = result.scalar_one_or_none() is not None
        if renewed:
            self.session.execute(
                update(WorkerRecord)
                .where(WorkerRecord.worker_id == worker_id)
                .values(last_heartbeat_at=now, active=True)
            )
        return renewed

    def owns_execution(self, task_id: str, execution_id: str, worker_id: str) -> bool:
        now = datetime.now(UTC)
        return (
            self.session.scalar(
                select(ExecutionAttemptRecord.execution_id).where(
                    ExecutionAttemptRecord.execution_id == execution_id,
                    ExecutionAttemptRecord.task_id == task_id,
                    ExecutionAttemptRecord.worker_id == worker_id,
                    ExecutionAttemptRecord.status == "RUNNING",
                    ExecutionAttemptRecord.lease_expires_at > now,
                    ExecutionAttemptRecord.task.has(TaskRecord.cancellation_requested.is_(False)),
                )
            )
            is not None
        )

    def finish_execution(
        self,
        task_id: str,
        execution_id: str,
        worker_id: str,
        status: str,
        failure_reason: str | None = None,
    ) -> bool:
        if status not in {"COMPLETED", "FAILED"}:
            raise ValueError("Execution attempts must finish as COMPLETED or FAILED.")
        now = datetime.now(UTC)
        task = self.session.execute(
            select(TaskRecord).where(TaskRecord.task_id == task_id).with_for_update()
        ).scalar_one_or_none()
        if task is None:
            return False
        finished_status = "FAILED" if task.cancellation_requested else status
        result = self.session.execute(
            update(ExecutionAttemptRecord)
            .where(
                ExecutionAttemptRecord.execution_id == execution_id,
                ExecutionAttemptRecord.task_id == task_id,
                ExecutionAttemptRecord.worker_id == worker_id,
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at > now,
            )
            .values(status=finished_status, finished_at=now, failure_reason=failure_reason)
            .returning(ExecutionAttemptRecord.execution_id)
        )
        if result.scalar_one_or_none() is None:
            return False
        if task.cancellation_requested:
            task.queue_state = "CANCELLED"
        else:
            task.queue_state = "COMPLETED" if status == "COMPLETED" else "FAILED"
        worker_active = self.session.scalar(
            select(func.count())
            .select_from(ExecutionAttemptRecord)
            .where(
                ExecutionAttemptRecord.worker_id == worker_id,
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at > now,
            )
        )
        self.session.execute(
            update(WorkerRecord)
            .where(WorkerRecord.worker_id == worker_id)
            .values(active=bool(worker_active))
        )
        self.session.flush()
        return True

    def recover_expired_executions(self, max_crash_retries: int = 2) -> int:
        now = datetime.now(UTC)
        result = self.session.execute(
            update(ExecutionAttemptRecord)
            .where(
                ExecutionAttemptRecord.status == "RUNNING",
                ExecutionAttemptRecord.lease_expires_at <= now,
            )
            .values(
                status="ABANDONED",
                finished_at=now,
                failure_reason="Execution lease expired; recovered during startup.",
            )
            .returning(
                ExecutionAttemptRecord.task_id,
                ExecutionAttemptRecord.attempt_number,
            )
        )
        recovered_attempts = result.all()
        for task_id, attempt_number in recovered_attempts:
            task = self.session.execute(
                select(TaskRecord).where(TaskRecord.task_id == task_id).with_for_update()
            ).scalar_one()
            if task.cancellation_requested:
                task.queue_state = "CANCELLED"
            elif task.status == "CREATED" and attempt_number <= max_crash_retries:
                task.queue_state = "QUEUED"
                task.available_at = now + timedelta(
                    seconds=min(5 * (2 ** max(attempt_number - 1, 0)), 300)
                )
            else:
                task.queue_state = "FAILED"
                if task.status in {
                    "WORKTREE_READY",
                    "PATCH_GENERATED",
                    "PATCH_APPLIED",
                    "VERIFYING",
                }:
                    task.status = "FAILED"
        return len(recovered_attempts)

    def list_execution_attempts(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[ExecutionAttemptRecord]:
        return list(
            self.session.execute(
                select(ExecutionAttemptRecord)
                .where(ExecutionAttemptRecord.task_id == task_id)
                .order_by(ExecutionAttemptRecord.attempt_number)
                .limit(limit)
                .offset(offset)
            ).scalars()
        )

    def create_task(self, task: EngineeringTask) -> None:
        if self.session.get(TaskRecord, task.task_id) is not None:
            raise ValueError(f"Task '{task.task_id}' already exists in the database.")
        self.session.add(
            TaskRecord(
                task_id=task.task_id,
                title=task.title,
                description=task.description,
                repository_path=task.repository_path,
                owner_id=task.owner_id,
                status=task.status.value,
                queue_state=task.queue_state,
                queue_priority=task.queue_priority,
                cancellation_requested=task.cancellation_requested,
                worktree_path=task.worktree_path,
                base_commit_sha=task.base_commit_sha,
                created_at=task.created_at,
                task_metadata=task.metadata,
            )
        )
        self.session.flush()

    def get_task(self, task_id: str) -> EngineeringTask | None:
        row = self.session.get(TaskRecord, task_id)
        return self._to_task(row) if row is not None else None

    def list_tasks(
        self, limit: int = 100, offset: int = 0, owner_id: str | None = None
    ) -> list[EngineeringTask]:
        statement = select(TaskRecord).order_by(TaskRecord.created_at, TaskRecord.task_id)
        if owner_id is not None:
            statement = statement.where(TaskRecord.owner_id == owner_id)
        rows = self.session.execute(statement.limit(limit).offset(offset)).scalars()
        return [self._to_task(row) for row in rows]

    def update_task(self, task_id: str, **updates: object) -> EngineeringTask:
        row = self.session.execute(
            select(TaskRecord).where(TaskRecord.task_id == task_id).with_for_update()
        ).scalar_one_or_none()
        if row is None:
            raise KeyError(f"Task '{task_id}' was not found.")
        return self._apply_task_updates(row, updates)

    def update_task_for_execution(
        self,
        task_id: str,
        execution_id: str,
        worker_id: str,
        updates: dict[str, object],
    ) -> EngineeringTask:
        row = self.session.execute(
            select(TaskRecord).where(TaskRecord.task_id == task_id).with_for_update()
        ).scalar_one_or_none()
        if row is None:
            raise KeyError(f"Task '{task_id}' was not found.")
        if not self.owns_execution(task_id, execution_id, worker_id):
            raise ValueError("Execution lease was lost; task state was not changed.")
        return self._apply_task_updates(row, updates)

    def _apply_task_updates(self, row: TaskRecord, updates: dict[str, object]) -> EngineeringTask:
        allowed = {"title", "description", "status", "worktree_path", "base_commit_sha", "metadata"}
        invalid = updates.keys() - allowed
        if invalid:
            raise ValueError(f"Unsupported task fields: {', '.join(sorted(invalid))}.")
        for key, value in updates.items():
            if key == "status" and isinstance(value, LifecycleStatus):
                row.status = value.value
            elif key == "metadata" and isinstance(value, dict):
                row.task_metadata = dict(value)
            elif value is not None:
                setattr(row, key, value)
        self.session.flush()
        return self._to_task(row)

    def store_worktree(self, task_id: str, record: WorktreeRecord) -> None:
        self._require_owned(task_id, record.task_id, "Worktree record")
        row = self.session.execute(
            select(WorktreeRecordDb).where(WorktreeRecordDb.task_id == task_id)
        ).scalar_one_or_none()
        values = {
            "original_repository_path": record.original_repository_path,
            "worktree_path": record.worktree_path,
            "base_commit_sha": record.base_commit_sha,
            "created_at": record.created_at,
            "dirty_repository": record.dirty_repository,
            "cleanup_completed": record.cleanup_completed,
        }
        if row is None:
            self.session.add(WorktreeRecordDb(task_id=task_id, **values))
        else:
            for key, value in values.items():
                setattr(row, key, value)
        self.session.flush()

    def get_worktree(self, task_id: str) -> WorktreeRecord | None:
        row = self.session.execute(
            select(WorktreeRecordDb).where(WorktreeRecordDb.task_id == task_id)
        ).scalar_one_or_none()
        if row is None:
            return None
        return WorktreeRecord(
            task_id=row.task_id,
            original_repository_path=row.original_repository_path,
            worktree_path=row.worktree_path,
            base_commit_sha=row.base_commit_sha,
            created_at=_utc_datetime(row.created_at),
            dirty_repository=row.dirty_repository,
            cleanup_completed=row.cleanup_completed,
        )

    def store_patch(self, task_id: str, patch: PatchArtifact) -> PatchArtifact:
        self._require_owned(task_id, patch.task_id, "Patch artifact")
        latest_version = self.session.scalar(
            select(func.max(PatchArtifactRecord.version)).where(
                PatchArtifactRecord.task_id == task_id
            )
        )
        version = int(latest_version or 0) + 1
        row = PatchArtifactRecord(
            task_id=task_id,
            patch_id=patch.patch_id,
            version=version,
            patch_sha256=patch.patch_sha256,
            patch_size=patch.patch_size,
            diff=patch.diff,
            changed_files=list(patch.changed_files),
            file_changes=[change.model_dump(mode="json") for change in patch.file_changes],
            changed_file_hashes=dict(patch.changed_file_hashes),
            created_at=patch.created_at,
            summary=patch.summary,
        )
        self.session.add(row)
        self.session.flush()
        return patch.model_copy(update={"version": version}, deep=True)

    def get_patch(self, task_id: str) -> PatchArtifact | None:
        row = self.session.execute(
            select(PatchArtifactRecord)
            .where(PatchArtifactRecord.task_id == task_id)
            .order_by(PatchArtifactRecord.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        return self._to_patch(row) if row is not None else None

    def list_patches(self, task_id: str, limit: int = 100, offset: int = 0) -> list[PatchArtifact]:
        rows = self.session.execute(
            select(PatchArtifactRecord)
            .where(PatchArtifactRecord.task_id == task_id)
            .order_by(PatchArtifactRecord.version)
            .limit(limit)
            .offset(offset)
        ).scalars()
        return [self._to_patch(row) for row in rows]

    def store_verification_report(
        self, task_id: str, report: VerificationReport
    ) -> VerificationReport:
        self._require_owned(task_id, report.task_id, "Verification report")
        latest_sequence = self.session.scalar(
            select(func.max(VerificationReportRecord.sequence)).where(
                VerificationReportRecord.task_id == task_id
            )
        )
        sequence = int(latest_sequence or 0) + 1
        report_id = report.report_id or f"report-{uuid.uuid4().hex}"
        row = VerificationReportRecord(
            report_id=report_id,
            task_id=task_id,
            sequence=sequence,
            status=report.status.value,
            summary=report.summary,
            generated_at=report.generated_at,
            docker_available=report.docker_available,
            image_available=report.image_available,
            checks=[
                VerificationCheckRecord(
                    check_id=check.check_id,
                    check_name=check.check_name,
                    command=list(check.command),
                    status=check.status.value,
                    failure_classification=check.failure_classification.value,
                    commands=[list(command) for command in check.commands],
                    mandatory=check.mandatory,
                    exit_code=check.exit_code,
                    duration_ms=check.duration_ms,
                    stdout=check.stdout,
                    stderr=check.stderr,
                    timestamp=check.timestamp,
                )
                for check in report.checks
            ],
        )
        self.session.add(row)
        self.session.flush()
        return report.model_copy(update={"report_id": report_id, "sequence": sequence}, deep=True)

    def get_verification_report(self, task_id: str) -> VerificationReport | None:
        row = self.session.execute(
            select(VerificationReportRecord)
            .options(selectinload(VerificationReportRecord.checks))
            .where(VerificationReportRecord.task_id == task_id)
            .order_by(VerificationReportRecord.sequence.desc())
            .limit(1)
        ).scalar_one_or_none()
        return self._to_report(row) if row is not None else None

    def list_verification_reports(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[VerificationReport]:
        rows = self.session.execute(
            select(VerificationReportRecord)
            .options(selectinload(VerificationReportRecord.checks))
            .where(VerificationReportRecord.task_id == task_id)
            .order_by(VerificationReportRecord.sequence)
            .limit(limit)
            .offset(offset)
        ).scalars()
        return [self._to_report(row) for row in rows]

    def store_vgro_decision(self, task_id: str, decision: VGRODecisionResult) -> VGRODecisionResult:
        self._require_owned(task_id, decision.task_id, "VGRO decision")
        if re.fullmatch(r"[0-9a-f]{64}", decision.evaluation_fingerprint) is None:
            raise ValueError("VGRO decisions require a lowercase SHA-256 evaluation fingerprint.")
        decision_id = f"vgro-{uuid.uuid4().hex}"
        created_at = datetime.now(UTC)
        row = VGRODecisionRecord(
            decision_id=decision_id,
            task_id=task_id,
            decision=decision.decision.value,
            explanation=decision.explanation,
            reason_codes=[item.value for item in decision.reason_codes],
            reasons=[item.model_dump(mode="json") for item in decision.reasons],
            evidence_references=list(decision.evidence_references),
            policy_version=decision.policy_version,
            another_attempt_permitted=decision.another_attempt_permitted,
            remaining_retry_budget=decision.remaining_retry_budget,
            remaining_repair_budget=decision.remaining_repair_budget,
            human_approval_required=decision.human_approval_required,
            evaluation_fingerprint=decision.evaluation_fingerprint,
            created_at=created_at,
        )
        self.session.add(row)
        self.session.flush()
        return decision.model_copy(
            update={"decision_id": decision_id, "created_at": created_at}, deep=True
        )

    def get_latest_vgro_decision(self, task_id: str) -> VGRODecisionResult | None:
        row = self.session.execute(
            select(VGRODecisionRecord)
            .where(VGRODecisionRecord.task_id == task_id)
            .order_by(VGRODecisionRecord.created_at.desc(), VGRODecisionRecord.decision_id.desc())
            .limit(1)
        ).scalar_one_or_none()
        return self._decision_from_record(row) if row is not None else None

    def list_vgro_decisions(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[VGRODecisionResult]:
        rows = self.session.execute(
            select(VGRODecisionRecord)
            .where(VGRODecisionRecord.task_id == task_id)
            .order_by(VGRODecisionRecord.created_at, VGRODecisionRecord.decision_id)
            .limit(limit)
            .offset(offset)
        ).scalars()
        return [self._decision_from_record(row) for row in rows]

    def initialize_budget(
        self, task_id: str, retry_budget: int, repair_budget: int
    ) -> tuple[int, int]:
        if retry_budget < 0 or repair_budget < 0:
            raise ValueError("Recovery budgets must be nonnegative.")
        insert = (
            postgres_insert(TaskBudgetRecord)
            if self.session.bind is not None and self.session.bind.dialect.name == "postgresql"
            else sqlite_insert(TaskBudgetRecord)
        )
        self.session.execute(
            insert.values(
                task_id=task_id,
                retry_remaining=retry_budget,
                repair_remaining=repair_budget,
                updated_at=datetime.now(UTC),
            ).on_conflict_do_nothing(index_elements=[TaskBudgetRecord.task_id])
        )
        self.session.execute(
            update(TaskBudgetRecord)
            .where(TaskBudgetRecord.task_id == task_id)
            .values(
                retry_remaining=func.min(TaskBudgetRecord.retry_remaining, retry_budget),
                repair_remaining=func.min(TaskBudgetRecord.repair_remaining, repair_budget),
                updated_at=datetime.now(UTC),
            )
        )
        return self.get_budget(task_id)

    def get_budget(self, task_id: str) -> tuple[int, int]:
        row = self.session.get(TaskBudgetRecord, task_id)
        return (row.retry_remaining, row.repair_remaining) if row else (0, 0)

    def record_recovery_attempt(
        self,
        request: RecoveryAttemptRequest,
        retry_budget: int,
        repair_budget: int,
        max_attempts: int | None = None,
    ) -> RecoveryAttempt:
        if request.previous_decision.value != request.attempt_type.value:
            raise ValueError("Attempt type must match the preceding VGRO decision.")
        if not request.triggering_reason_codes:
            raise ValueError("A recovery attempt requires at least one triggering reason.")
        previous = self.session.execute(
            select(VGRODecisionRecord)
            .where(VGRODecisionRecord.task_id == request.task_id)
            .order_by(VGRODecisionRecord.created_at.desc(), VGRODecisionRecord.decision_id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if previous is None or (
            previous.decision != request.previous_decision.value
            or not previous.another_attempt_permitted
            or (
                request.authorizing_decision_id is not None
                and previous.decision_id != request.authorizing_decision_id
            )
        ):
            raise ValueError("The latest VGRO decision does not permit this recovery attempt.")
        authorizing_decision_id = previous.decision_id
        if request.expected_patch_id is not None:
            current_patch = self.get_patch(request.task_id)
            if current_patch is None or current_patch.patch_id != request.expected_patch_id:
                raise ValueError("Patch evidence changed after VGRO authorized recovery.")
        if request.expected_report_id is not None:
            current_report = self.get_verification_report(request.task_id)
            if current_report is None or current_report.report_id != request.expected_report_id:
                raise ValueError("Verification evidence changed after VGRO authorized recovery.")
        existing_attempt_count = int(
            self.session.scalar(
                select(func.count())
                .select_from(RecoveryAttemptRecord)
                .where(RecoveryAttemptRecord.task_id == request.task_id)
            )
            or 0
        )
        if max_attempts is not None and existing_attempt_count >= max_attempts:
            raise ValueError("The maximum recovery-attempt count is exhausted.")
        prior_attempt = self.session.execute(
            select(RecoveryAttemptRecord.attempt_id).where(
                RecoveryAttemptRecord.task_id == request.task_id,
                RecoveryAttemptRecord.authorizing_decision_id == authorizing_decision_id,
            )
        ).scalar_one_or_none()
        if prior_attempt is not None:
            raise ValueError("This VGRO decision has already authorized a recovery attempt.")
        self.initialize_budget(request.task_id, retry_budget, repair_budget)

        column = (
            TaskBudgetRecord.retry_remaining
            if request.attempt_type == VGROAttemptType.RETRY
            else TaskBudgetRecord.repair_remaining
        )
        remaining = self.session.execute(
            update(TaskBudgetRecord)
            .where(TaskBudgetRecord.task_id == request.task_id, column > 0)
            .values({column.key: column - 1, "updated_at": datetime.now(UTC)})
            .returning(
                TaskBudgetRecord.retry_remaining,
                TaskBudgetRecord.repair_remaining,
            )
        ).one_or_none()
        if remaining is None:
            raise ValueError(
                f"The {request.attempt_type.value.lower()} attempt budget is exhausted."
            )
        retry_remaining, repair_remaining = remaining
        next_number = (
            int(
                self.session.scalar(
                    select(func.max(RecoveryAttemptRecord.attempt_number)).where(
                        RecoveryAttemptRecord.task_id == request.task_id
                    )
                )
                or 0
            )
            + 1
        )
        attempt = RecoveryAttempt(
            attempt_id=f"attempt-{uuid.uuid4().hex}",
            task_id=request.task_id,
            attempt_number=next_number,
            attempt_type=request.attempt_type,
            previous_decision=request.previous_decision,
            triggering_reason_codes=request.triggering_reason_codes,
            result=RecoveryAttemptStatus.STARTED,
            authorizing_decision_id=authorizing_decision_id,
            correlation_id=request.correlation_id or f"recovery-{uuid.uuid4().hex}",
            started_at=datetime.now(UTC),
            original_patch_id=request.original_patch_id,
            remaining_retry_budget=retry_remaining,
            remaining_repair_budget=repair_remaining,
        )
        self.session.add(
            RecoveryAttemptRecord(
                attempt_id=attempt.attempt_id,
                task_id=attempt.task_id,
                attempt_number=attempt.attempt_number,
                attempt_type=attempt.attempt_type.value,
                previous_decision=attempt.previous_decision.value,
                triggering_reason_codes=[code.value for code in attempt.triggering_reason_codes],
                result=attempt.result.value,
                timestamp=attempt.timestamp,
                authorizing_decision_id=attempt.authorizing_decision_id,
                correlation_id=attempt.correlation_id,
                provider_id=attempt.provider_id,
                started_at=attempt.started_at,
                original_patch_id=attempt.original_patch_id,
                remaining_retry_budget=retry_remaining,
                remaining_repair_budget=repair_remaining,
            )
        )
        self.session.flush()
        return attempt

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
        row = self.session.get(RecoveryAttemptRecord, attempt_id)
        if row is None or row.task_id != task_id:
            raise KeyError(f"Recovery attempt '{attempt_id}' was not found.")
        if row.result != RecoveryAttemptStatus.STARTED.value:
            raise ValueError("Recovery attempt has already reached a terminal state.")
        if result == RecoveryAttemptStatus.STARTED:
            raise ValueError("A recovery attempt must be completed with a terminal outcome.")
        if (
            resulting_patch_id is not None
            and self.session.execute(
                select(PatchArtifactRecord.id).where(
                    PatchArtifactRecord.task_id == task_id,
                    PatchArtifactRecord.patch_id == resulting_patch_id,
                )
            ).scalar_one_or_none()
            is None
        ):
            raise ValueError("Resulting patch belongs to a different task or does not exist.")
        if (
            verification_report_id is not None
            and self.session.execute(
                select(VerificationReportRecord.id).where(
                    VerificationReportRecord.task_id == task_id,
                    VerificationReportRecord.report_id == verification_report_id,
                )
            ).scalar_one_or_none()
            is None
        ):
            raise ValueError("Verification report belongs to a different task or does not exist.")
        if (
            subsequent_decision_id is not None
            and self.session.execute(
                select(VGRODecisionRecord.decision_id).where(
                    VGRODecisionRecord.task_id == task_id,
                    VGRODecisionRecord.decision_id == subsequent_decision_id,
                )
            ).scalar_one_or_none()
            is None
        ):
            raise ValueError("VGRO decision belongs to a different task or does not exist.")
        row.result = result.value
        row.ended_at = datetime.now(UTC)
        row.resulting_patch_id = resulting_patch_id
        row.verification_report_id = verification_report_id
        row.subsequent_decision_id = subsequent_decision_id
        row.failure_reason = failure_reason
        self.session.flush()
        return self._attempt_from_record(row)

    def set_recovery_provider_identity(
        self, task_id: str, attempt_id: str, provider_id: str
    ) -> RecoveryAttempt:
        row = self.session.get(RecoveryAttemptRecord, attempt_id)
        if row is None or row.task_id != task_id:
            raise KeyError(f"Recovery attempt '{attempt_id}' was not found.")
        if row.result != RecoveryAttemptStatus.STARTED.value:
            raise ValueError("A recovery attempt provider identity can only be set while started.")
        if not provider_id or len(provider_id) > 128:
            raise ValueError("Recovery attempt provider identity is invalid.")
        row.provider_id = provider_id
        self.session.flush()
        return self._attempt_from_record(row)

    def abort_interrupted_recovery_attempts(self, started_before: datetime | None = None) -> int:
        predicate = RecoveryAttemptRecord.result == RecoveryAttemptStatus.STARTED.value
        if started_before is not None:
            predicate = predicate & (RecoveryAttemptRecord.started_at < started_before)
        now = datetime.now(UTC)
        rows = list(self.session.execute(select(RecoveryAttemptRecord).where(predicate)).scalars())
        for row in rows:
            row.result = RecoveryAttemptStatus.ABORTED.value
            row.ended_at = now
            row.failure_reason = "Recovery was interrupted by application shutdown or restart."
        self.session.flush()
        return len(rows)

    def link_recovery_decision(self, task_id: str, attempt_id: str, decision_id: str) -> None:
        row = self.session.get(RecoveryAttemptRecord, attempt_id)
        if row is None or row.task_id != task_id:
            raise KeyError(f"Recovery attempt '{attempt_id}' was not found.")
        if row.result == RecoveryAttemptStatus.STARTED.value:
            raise ValueError("A subsequent decision can only be linked after an attempt ends.")
        if row.subsequent_decision_id is not None:
            raise ValueError("A subsequent VGRO decision is already linked.")
        decision = self.session.get(VGRODecisionRecord, decision_id)
        if decision is None or decision.task_id != task_id:
            raise ValueError("VGRO decision belongs to a different task or does not exist.")
        row.subsequent_decision_id = decision_id
        self.session.flush()

    def list_recovery_attempts(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[RecoveryAttempt]:
        rows = self.session.execute(
            select(RecoveryAttemptRecord)
            .where(RecoveryAttemptRecord.task_id == task_id)
            .order_by(RecoveryAttemptRecord.attempt_number)
            .limit(limit)
            .offset(offset)
        ).scalars()
        return [self._attempt_from_record(row) for row in rows]

    def create_experiment(
        self,
        task_id: str,
        name: str,
        metadata: dict[str, Any],
        evaluation_fingerprint: str,
    ) -> ExperimentRunRecord:
        if re.fullmatch(r"[0-9a-f]{64}", evaluation_fingerprint) is None:
            raise ValueError("Experiments require a lowercase SHA-256 evaluation fingerprint.")
        row = ExperimentRunRecord(
            experiment_id=f"exp-{uuid.uuid4().hex}",
            task_id=task_id,
            name=name,
            status="PENDING",
            experiment_metadata=metadata,
            evaluation_fingerprint=evaluation_fingerprint,
            created_at=datetime.now(UTC),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def get_experiment(self, experiment_id: str) -> ExperimentRunRecord | None:
        return self.session.get(ExperimentRunRecord, experiment_id)

    def list_experiments(
        self, task_id: str, limit: int = 100, offset: int = 0
    ) -> list[ExperimentRunRecord]:
        return list(
            self.session.execute(
                select(ExperimentRunRecord)
                .where(ExperimentRunRecord.task_id == task_id)
                .order_by(ExperimentRunRecord.created_at, ExperimentRunRecord.experiment_id)
                .limit(limit)
                .offset(offset)
            ).scalars()
        )

    def update_experiment(self, experiment_id: str, status: str) -> ExperimentRunRecord:
        row = self.session.get(ExperimentRunRecord, experiment_id)
        if row is None:
            raise KeyError(f"Experiment '{experiment_id}' was not found.")
        transitions = {
            "PENDING": {"RUNNING", "CANCELLED"},
            "RUNNING": {"COMPLETED", "FAILED", "CANCELLED"},
            "COMPLETED": set(),
            "FAILED": set(),
            "CANCELLED": set(),
        }
        if status not in transitions.get(row.status, set()):
            raise ValueError(f"Invalid experiment transition: {row.status} -> {status}.")
        row.status = status
        if status in {"COMPLETED", "FAILED", "CANCELLED"}:
            row.completed_at = datetime.now(UTC)
        self.session.flush()
        return row

    @staticmethod
    def _require_owned(expected: str, actual: str, label: str) -> None:
        if expected != actual:
            raise ValueError(f"{label} belongs to a different task.")

    def _lock_queue(self) -> None:
        dialect = self.session.get_bind().dialect.name
        insert = postgres_insert if dialect == "postgresql" else sqlite_insert
        self.session.execute(
            insert(QueueLockRecord)
            .values(lock_id="global")
            .on_conflict_do_nothing(index_elements=["lock_id"])
        )
        self.session.execute(
            select(QueueLockRecord).where(QueueLockRecord.lock_id == "global").with_for_update()
        ).scalar_one()

    @staticmethod
    def _to_task(row: TaskRecord) -> EngineeringTask:
        return EngineeringTask(
            task_id=row.task_id,
            title=row.title,
            description=row.description,
            repository_path=row.repository_path,
            owner_id=row.owner_id,
            status=LifecycleStatus(row.status),
            queue_state=row.queue_state,
            queue_priority=row.queue_priority,
            cancellation_requested=row.cancellation_requested,
            worktree_path=row.worktree_path,
            base_commit_sha=row.base_commit_sha,
            created_at=_utc_datetime(row.created_at),
            metadata=row.task_metadata or {},
        )

    @staticmethod
    def _to_patch(row: PatchArtifactRecord) -> PatchArtifact:
        return PatchArtifact(
            task_id=row.task_id,
            patch_id=row.patch_id,
            version=row.version,
            patch_sha256=row.patch_sha256,
            patch_size=row.patch_size,
            diff=row.diff,
            changed_files=row.changed_files,
            file_changes=[FileChange.model_validate(change) for change in row.file_changes],
            changed_file_hashes=row.changed_file_hashes,
            created_at=_utc_datetime(row.created_at),
            summary=row.summary,
        )

    @staticmethod
    def _to_report(row: VerificationReportRecord) -> VerificationReport:
        return VerificationReport(
            task_id=row.task_id,
            report_id=row.report_id,
            sequence=row.sequence,
            status=ReportStatus(row.status),
            summary=row.summary,
            generated_at=_utc_datetime(row.generated_at),
            checks=[
                VerificationCheck(
                    check_id=check.check_id,
                    check_name=check.check_name,
                    command=check.command,
                    status=CheckStatus(check.status),
                    failure_classification=FailureClassification(check.failure_classification),
                    commands=check.commands,
                    mandatory=check.mandatory,
                    exit_code=check.exit_code,
                    duration_ms=check.duration_ms,
                    stdout=check.stdout,
                    stderr=check.stderr,
                    timestamp=_utc_datetime(check.timestamp),
                )
                for check in row.checks
            ],
            docker_available=row.docker_available,
            image_available=row.image_available,
        )

    @staticmethod
    def _decision_from_record(row: VGRODecisionRecord) -> VGRODecisionResult:
        return VGRODecisionResult(
            decision_id=row.decision_id,
            task_id=row.task_id,
            decision=VGRODecision(row.decision),
            explanation=row.explanation,
            reason_codes=[VGROReasonCode(code) for code in row.reason_codes],
            reasons=[VGROReason.model_validate(reason) for reason in row.reasons],
            evidence_references=row.evidence_references,
            policy_version=row.policy_version,
            another_attempt_permitted=row.another_attempt_permitted,
            remaining_retry_budget=row.remaining_retry_budget,
            remaining_repair_budget=row.remaining_repair_budget,
            human_approval_required=row.human_approval_required,
            evaluation_fingerprint=row.evaluation_fingerprint,
            created_at=_utc_datetime(row.created_at),
        )

    @staticmethod
    def _attempt_from_record(row: RecoveryAttemptRecord) -> RecoveryAttempt:
        return RecoveryAttempt(
            attempt_id=row.attempt_id,
            task_id=row.task_id,
            attempt_number=row.attempt_number,
            attempt_type=VGROAttemptType(row.attempt_type),
            previous_decision=VGRODecision(row.previous_decision),
            triggering_reason_codes=[VGROReasonCode(code) for code in row.triggering_reason_codes],
            result=RecoveryAttemptStatus(row.result),
            timestamp=_utc_datetime(row.timestamp),
            authorizing_decision_id=row.authorizing_decision_id,
            correlation_id=row.correlation_id,
            provider_id=row.provider_id,
            started_at=_utc_datetime(row.started_at) if row.started_at else None,
            ended_at=_utc_datetime(row.ended_at) if row.ended_at else None,
            original_patch_id=row.original_patch_id,
            resulting_patch_id=row.resulting_patch_id,
            verification_report_id=row.verification_report_id,
            subsequent_decision_id=row.subsequent_decision_id,
            failure_reason=row.failure_reason,
            remaining_retry_budget=row.remaining_retry_budget,
            remaining_repair_budget=row.remaining_repair_budget,
        )
