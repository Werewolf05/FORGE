from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection

from app.config import load_settings
from app.db.database import Database
from app.db.migrations import (
    execution_events,
    generation_attempts,
    latest_vgro_decisions,
    patch_history,
    patches,
    recovery_attempts,
    tasks,
    verification_history,
    verification_reports,
    vgro_decisions,
    worktrees,
)
from app.db.models import GenerationAttemptRecord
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
    VGROAttemptType,
    VGRODecisionResult,
    VGROPolicy,
)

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
    LifecycleStatus.FAILED: {LifecycleStatus.PATCH_APPLIED},
    LifecycleStatus.INCOMPLETE: {LifecycleStatus.PATCH_APPLIED},
    LifecycleStatus.BLOCKED: {LifecycleStatus.PATCH_APPLIED},
    LifecycleStatus.REJECTED: set(),
    LifecycleStatus.HUMAN_REVIEW_REQUIRED: set(),
}


class TaskService:
    """Transactional task and execution evidence repository."""

    def __init__(self, database: Database | str | None = None) -> None:
        if isinstance(database, Database):
            self.database = database
        else:
            config = load_settings()
            self.database = Database(database or config.database_url)

    def create_task(self, title: str, description: str, repository_path: str) -> EngineeringTask:
        task = EngineeringTask(
            task_id=f"task-{uuid.uuid4().hex}",
            title=title,
            description=description,
            repository_path=repository_path,
        )
        data = task.model_dump(mode="json")
        with self.database.engine.begin() as connection:
            connection.execute(
                insert(tasks).values(
                    task_id=task.task_id,
                    data=data,
                    updated_at=task.created_at,
                )
            )
            self._record_event(connection, task, "task_created")
        return task.model_copy(deep=True)

    def get_task(self, task_id: str) -> EngineeringTask:
        with self.database.engine.connect() as connection:
            row = connection.execute(
                select(tasks.c.data).where(tasks.c.task_id == task_id)
            ).first()
        if row is None:
            raise KeyError(f"Task '{task_id}' was not found.")
        return EngineeringTask.model_validate(row.data)

    def update_task(self, task_id: str, **updates: object) -> EngineeringTask:
        with self.database.engine.begin() as connection:
            row = connection.execute(
                select(tasks.c.data)
                .where(tasks.c.task_id == task_id)
                .with_for_update()
            ).first()
            if row is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            task = EngineeringTask.model_validate(row.data)
            updated = task.model_copy(update=updates, deep=True)
            if updated.status != task.status and updated.status not in _TRANSITIONS[task.status]:
                raise ValueError(f"Invalid task transition: {task.status} -> {updated.status}.")
            connection.execute(
                update(tasks)
                .where(tasks.c.task_id == task_id)
                .values(data=updated.model_dump(mode="json"), updated_at=datetime.now(UTC))
            )
            stage = str(updated.metadata.get("execution_stage", updated.status.value.lower()))
            self._record_event(connection, updated, stage)
        return updated.model_copy(deep=True)

    def store_worktree(self, task_id: str, record: WorktreeRecord) -> None:
        self._require_matching_task(task_id, record.task_id, "Worktree record")
        self._store_one(worktrees, task_id, record.model_dump(mode="json"), "worktree_ready")

    def get_worktree(self, task_id: str) -> WorktreeRecord:
        return WorktreeRecord.model_validate(self._get_one(worktrees, task_id, "Worktree"))

    def store_patch(self, task_id: str, patch: PatchArtifact) -> None:
        self._require_matching_task(task_id, patch.task_id, "Patch artifact")
        data = patch.model_dump(mode="json")
        with self.database.engine.begin() as connection:
            self._require_task(connection, task_id)
            self._persist_patch(connection, task_id, patch, data)

    def store_applied_patch(
        self,
        task_id: str,
        patch: PatchArtifact,
        metadata: dict[str, Any],
        *,
        recovery: bool = False,
    ) -> EngineeringTask:
        self._require_matching_task(task_id, patch.task_id, "Patch artifact")
        with self.database.engine.begin() as connection:
            row = connection.execute(
                select(tasks.c.data).where(tasks.c.task_id == task_id).with_for_update()
            ).first()
            if row is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            task = EngineeringTask.model_validate(row.data)
            self._persist_patch(
                connection, task_id, patch, patch.model_dump(mode="json")
            )
            if recovery:
                applied = task.model_copy(
                    update={
                        "status": LifecycleStatus.PATCH_APPLIED,
                        "metadata": metadata,
                    },
                    deep=True,
                )
                if applied.status not in _TRANSITIONS[task.status]:
                    raise ValueError(f"Invalid task transition: {task.status} -> {applied.status}.")
                self._save_task(connection, applied, "recovery_patch_applied")
                return applied.model_copy(deep=True)

            generated = task.model_copy(update={"status": LifecycleStatus.PATCH_GENERATED})
            if generated.status not in _TRANSITIONS[task.status]:
                raise ValueError(f"Invalid task transition: {task.status} -> {generated.status}.")
            self._save_task(connection, generated, "proposal_accepted")
            applied = generated.model_copy(
                update={"status": LifecycleStatus.PATCH_APPLIED, "metadata": metadata},
                deep=True,
            )
            if applied.status not in _TRANSITIONS[generated.status]:
                raise ValueError(
                    f"Invalid task transition: {generated.status} -> {applied.status}."
                )
            self._save_task(connection, applied, "patch_applied")
            return applied.model_copy(deep=True)

    def get_patch(self, task_id: str) -> PatchArtifact:
        return PatchArtifact.model_validate(self._get_one(patches, task_id, "Patch"))

    def store_verification_report(self, task_id: str, report: VerificationReport) -> None:
        self._require_matching_task(task_id, report.task_id, "Verification report")
        data = report.model_dump(mode="json")
        with self.database.engine.begin() as connection:
            self._require_task(connection, task_id)
            self._upsert_task_data(connection, verification_reports, task_id, data)
            connection.execute(
                insert(verification_history).values(
                    report_id=f"report-{uuid.uuid4().hex}",
                    task_id=task_id,
                    data=data,
                    created_at=report.generated_at,
                )
            )
            self._record_event(
                connection,
                self._task_from_connection(connection, task_id),
                f"verification_{report.status.value.lower()}",
            )

    def store_verification_result(
        self,
        task_id: str,
        report: VerificationReport,
        metadata: dict[str, Any],
    ) -> EngineeringTask:
        self._require_matching_task(task_id, report.task_id, "Verification report")
        status = LifecycleStatus(report.status.value)
        with self.database.engine.begin() as connection:
            row = connection.execute(
                select(tasks.c.data).where(tasks.c.task_id == task_id).with_for_update()
            ).first()
            if row is None:
                raise KeyError(f"Task '{task_id}' was not found.")
            task = EngineeringTask.model_validate(row.data)
            if status not in _TRANSITIONS[task.status]:
                raise ValueError(f"Invalid task transition: {task.status} -> {status}.")
            data = report.model_dump(mode="json")
            self._upsert_task_data(connection, verification_reports, task_id, data)
            connection.execute(
                insert(verification_history).values(
                    report_id=f"report-{uuid.uuid4().hex}",
                    task_id=task_id,
                    data=data,
                    created_at=report.generated_at,
                )
            )
            updated = task.model_copy(
                update={"status": status, "metadata": metadata},
                deep=True,
            )
            self._save_task(
                connection,
                updated,
                f"verification_{report.status.value.lower()}",
            )
            return updated.model_copy(deep=True)

    def get_verification_report(self, task_id: str) -> VerificationReport:
        return VerificationReport.model_validate(
            self._get_one(verification_reports, task_id, "Verification report")
        )

    def list_patch_history(self, task_id: str) -> list[PatchArtifact]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(patch_history.c.data)
                .where(patch_history.c.task_id == task_id)
                .order_by(patch_history.c.created_at)
            ).all()
        return [PatchArtifact.model_validate(row.data) for row in rows]

    def list_verification_history(self, task_id: str) -> list[VerificationReport]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(verification_history.c.data)
                .where(verification_history.c.task_id == task_id)
                .order_by(verification_history.c.created_at)
            ).all()
        return [VerificationReport.model_validate(row.data) for row in rows]

    def store_vgro_decision(self, task_id: str, decision: VGRODecisionResult) -> None:
        self._require_matching_task(task_id, decision.task_id, "VGRO decision")
        data = decision.model_dump(mode="json")
        decision_id = f"decision-{uuid.uuid4().hex}"
        with self.database.engine.begin() as connection:
            self._require_task(connection, task_id)
            connection.execute(
                insert(vgro_decisions).values(
                    decision_id=decision_id,
                    task_id=task_id,
                    data=data,
                    created_at=datetime.now(UTC),
                )
            )
            exists = connection.execute(
                select(latest_vgro_decisions.c.task_id).where(
                    latest_vgro_decisions.c.task_id == task_id
                )
            ).first()
            if exists:
                connection.execute(
                    update(latest_vgro_decisions)
                    .where(latest_vgro_decisions.c.task_id == task_id)
                    .values(data=data)
                )
            else:
                connection.execute(
                    insert(latest_vgro_decisions).values(task_id=task_id, data=data)
                )
            task = EngineeringTask.model_validate(
                connection.execute(
                    select(tasks.c.data).where(tasks.c.task_id == task_id)
                ).scalar_one()
            )
            self._record_event(
                connection,
                task,
                "vgro_decision",
                {"decision": decision.decision.value, "decision_id": decision_id},
            )

    def get_latest_vgro_decision(self, task_id: str) -> VGRODecisionResult:
        return VGRODecisionResult.model_validate(
            self._get_one(latest_vgro_decisions, task_id, "VGRO decision")
        )

    def list_vgro_decisions(self, task_id: str) -> list[VGRODecisionResult]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(vgro_decisions.c.data)
                .where(vgro_decisions.c.task_id == task_id)
                .order_by(vgro_decisions.c.created_at)
            ).all()
        return [VGRODecisionResult.model_validate(row.data) for row in rows]

    def store_generation_attempt(self, attempt: GenerationAttemptRecord) -> None:
        with self.database.engine.begin() as connection:
            self._require_task(connection, attempt.task_id)
            connection.execute(
                insert(generation_attempts).values(
                    attempt_id=attempt.attempt_id,
                    task_id=attempt.task_id,
                    provider_id=attempt.provider_id,
                    provider_version=attempt.provider_version,
                    model_id=attempt.model_id,
                    execution_status=attempt.execution_status,
                    duration_ms=attempt.duration_ms,
                    context_sha256=attempt.context_sha256,
                    proposal_outcome=attempt.proposal_outcome,
                    error_category=attempt.error_category,
                    created_at=attempt.created_at,
                )
            )
            self._record_event(
                connection,
                self._task_from_connection(connection, attempt.task_id),
                "provider_attempt",
                {
                    "attempt_id": attempt.attempt_id,
                    "provider_id": attempt.provider_id,
                    "model_id": attempt.model_id,
                    "execution_status": attempt.execution_status,
                    "proposal_outcome": attempt.proposal_outcome,
                    "error_category": attempt.error_category,
                    "context_sha256": attempt.context_sha256,
                    "duration_ms": attempt.duration_ms,
                },
            )

    def list_generation_attempts(self, task_id: str) -> list[GenerationAttemptRecord]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(generation_attempts)
                .where(generation_attempts.c.task_id == task_id)
                .order_by(generation_attempts.c.created_at)
            ).mappings().all()
        return [
            GenerationAttemptRecord(
                attempt_id=row["attempt_id"],
                task_id=row["task_id"],
                provider_id=row["provider_id"],
                provider_version=row["provider_version"],
                model_id=row["model_id"],
                execution_status=row["execution_status"],
                duration_ms=row["duration_ms"],
                context_sha256=row["context_sha256"],
                proposal_outcome=row["proposal_outcome"],
                error_category=row["error_category"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def list_execution_events(self, task_id: str) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(execution_events)
                .where(execution_events.c.task_id == task_id)
                .order_by(execution_events.c.event_id)
            ).mappings().all()
        return [
            {
                "stage": row["stage"],
                "status": row["status"],
                "details": row["details"],
                "created_at": row["created_at"].isoformat(),
            }
            for row in rows
        ]

    def list_recovery_attempts(self, task_id: str) -> list[RecoveryAttempt]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(recovery_attempts.c.data)
                .where(recovery_attempts.c.task_id == task_id)
                .order_by(recovery_attempts.c.attempt_number)
            ).all()
        return [RecoveryAttempt.model_validate(row.data) for row in rows]

    def store_recovery_attempt(
        self,
        request: RecoveryAttemptRequest,
        policy: VGROPolicy,
    ) -> RecoveryAttempt:
        if request.previous_decision.value != request.attempt_type.value:
            raise ValueError("Attempt type must match the preceding VGRO decision.")
        if not request.triggering_reason_codes:
            raise ValueError("A recovery attempt requires at least one triggering reason.")
        with self.database.engine.begin() as connection:
            task_row = connection.execute(
                select(tasks.c.task_id)
                .where(tasks.c.task_id == request.task_id)
                .with_for_update()
            ).first()
            if task_row is None:
                raise KeyError(f"Task '{request.task_id}' was not found.")
            rows = connection.execute(
                select(recovery_attempts.c.data).where(
                    recovery_attempts.c.task_id == request.task_id
                )
            ).all()
            attempts = [RecoveryAttempt.model_validate(row.data) for row in rows]
            type_count = sum(attempt.attempt_type == request.attempt_type for attempt in attempts)
            budget = (
                policy.max_retry_attempts
                if request.attempt_type == VGROAttemptType.RETRY
                else policy.max_repair_attempts
            )
            if type_count >= budget:
                raise ValueError(
                    f"The {request.attempt_type.value.lower()} attempt budget is exhausted."
                )
            retry_count = sum(
                attempt.attempt_type == VGROAttemptType.RETRY for attempt in attempts
            ) + (request.attempt_type == VGROAttemptType.RETRY)
            repair_count = sum(
                attempt.attempt_type == VGROAttemptType.REPAIR for attempt in attempts
            ) + (request.attempt_type == VGROAttemptType.REPAIR)
            attempt = RecoveryAttempt(
                task_id=request.task_id,
                attempt_number=len(attempts) + 1,
                attempt_type=request.attempt_type,
                previous_decision=request.previous_decision,
                triggering_reason_codes=request.triggering_reason_codes,
                result=request.result,
                remaining_retry_budget=max(0, policy.max_retry_attempts - retry_count),
                remaining_repair_budget=max(0, policy.max_repair_attempts - repair_count),
            )
            data = attempt.model_dump(mode="json")
            connection.execute(
                insert(recovery_attempts).values(
                    attempt_id=f"recovery-{uuid.uuid4().hex}",
                    task_id=request.task_id,
                    attempt_number=attempt.attempt_number,
                    attempt_type=attempt.attempt_type.value,
                    data=data,
                    created_at=attempt.timestamp,
                )
            )
            self._record_event(
                connection,
                self._task_from_connection(connection, request.task_id),
                "recovery_attempt",
                {"attempt_number": attempt.attempt_number, "attempt_type": attempt.attempt_type.value},
            )
            return attempt.model_copy(deep=True)

    def all_tasks(self) -> Iterable[EngineeringTask]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(tasks.c.data).order_by(tasks.c.updated_at.desc())
            ).all()
        return [EngineeringTask.model_validate(row.data) for row in rows]

    def metrics(self) -> dict[str, Any]:
        task_records = list(self.all_tasks())
        statuses: dict[str, int] = {}
        decisions: dict[str, int] = {}
        verification_reports = 0
        verified_reports = 0
        for task in task_records:
            statuses[task.status.value] = statuses.get(task.status.value, 0) + 1
            try:
                decision = self.get_latest_vgro_decision(task.task_id)
            except KeyError:
                decision = None
            if decision is not None:
                decisions[decision.decision.value] = (
                    decisions.get(decision.decision.value, 0) + 1
                )
            try:
                report = self.get_verification_report(task.task_id)
            except KeyError:
                continue
            verification_reports += 1
            if report.status.value == "VERIFIED":
                verified_reports += 1

        with self.database.engine.connect() as connection:
            attempts = connection.execute(select(generation_attempts)).mappings().all()
        provider_attempt_count = len(attempts)
        provider_failures = sum(
            row["execution_status"] in {"provider_failed", "context_failed"}
            for row in attempts
        )
        recovery_attempts = [
            attempt
            for task in task_records
            for attempt in self.list_recovery_attempts(task.task_id)
        ]
        recovery_successes = sum(
            attempt.result.value == "SUCCEEDED" for attempt in recovery_attempts
        )
        total_tasks = len(task_records)
        return {
            "task_count": total_tasks,
            "task_status_counts": statuses,
            "vgro_decision_counts": decisions,
            "verification_report_count": verification_reports,
            "verification_success_rate": (
                verified_reports / verification_reports if verification_reports else None
            ),
            "provider_attempt_count": provider_attempt_count,
            "provider_failure_rate": (
                provider_failures / provider_attempt_count if provider_attempt_count else None
            ),
            "recovery_attempt_count": len(recovery_attempts),
            "recovery_success_rate": (
                recovery_successes / len(recovery_attempts) if recovery_attempts else None
            ),
            "false_accept_rate": None,
            "false_rejection_rate": None,
            "metric_source": "persisted execution records; false decision rates require labeled ground truth",
        }

    def _store_one(self, table: Any, task_id: str, data: dict[str, Any], stage: str) -> None:
        with self.database.engine.begin() as connection:
            self._require_task(connection, task_id)
            self._upsert_task_data(connection, table, task_id, data)
            self._record_event(
                connection, self._task_from_connection(connection, task_id), stage
            )

    def _persist_patch(
        self,
        connection: Connection,
        task_id: str,
        patch: PatchArtifact,
        data: dict[str, Any],
    ) -> None:
        self._upsert_task_data(connection, patches, task_id, data)
        connection.execute(
            insert(patch_history).values(
                patch_id=f"history-{uuid.uuid4().hex}",
                task_id=task_id,
                data=data,
                created_at=patch.created_at,
            )
        )
        self._record_event(
            connection, self._task_from_connection(connection, task_id), "patch_persisted"
        )

    def _save_task(
        self, connection: Connection, task: EngineeringTask, stage: str
    ) -> None:
        connection.execute(
            update(tasks)
            .where(tasks.c.task_id == task.task_id)
            .values(data=task.model_dump(mode="json"), updated_at=datetime.now(UTC))
        )
        self._record_event(connection, task, stage)

    @staticmethod
    def _upsert_task_data(
        connection: Connection, table: Any, task_id: str, data: dict[str, Any]
    ) -> None:
        existing = connection.execute(
            select(table.c.task_id).where(table.c.task_id == task_id)
        ).first()
        if existing:
            connection.execute(
                update(table).where(table.c.task_id == task_id).values(data=data)
            )
        else:
            connection.execute(insert(table).values(task_id=task_id, data=data))

    def _get_one(self, table: Any, task_id: str, label: str) -> dict[str, Any]:
        with self.database.engine.connect() as connection:
            row = connection.execute(
                select(table.c.data).where(table.c.task_id == task_id)
            ).first()
        if row is None:
            self._require_existing_task(task_id)
            raise KeyError(f"{label} for task '{task_id}' was not found.")
        data = row.data
        if not isinstance(data, dict):
            raise TypeError(f"Persisted {label.lower()} data is malformed.")
        return data

    def _require_existing_task(self, task_id: str) -> None:
        with self.database.engine.connect() as connection:
            self._require_task(connection, task_id)

    @staticmethod
    def _require_task(connection: Connection, task_id: str) -> None:
        exists = connection.execute(
            select(tasks.c.task_id).where(tasks.c.task_id == task_id)
        ).first()
        if exists is None:
            raise KeyError(f"Task '{task_id}' was not found.")

    @staticmethod
    def _task_from_connection(connection: Connection, task_id: str) -> EngineeringTask:
        row = connection.execute(
            select(tasks.c.data).where(tasks.c.task_id == task_id)
        ).first()
        if row is None:
            raise KeyError(f"Task '{task_id}' was not found.")
        return EngineeringTask.model_validate(row.data)

    @staticmethod
    def _record_event(
        connection: Connection,
        task: EngineeringTask,
        stage: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        connection.execute(
            insert(execution_events).values(
                task_id=task.task_id,
                stage=stage,
                status=task.status.value,
                details=details or {},
                created_at=datetime.now(UTC),
            )
        )

    @staticmethod
    def _require_matching_task(task_id: str, record_task_id: str, label: str) -> None:
        if task_id != record_task_id:
            raise ValueError(f"{label} belongs to a different task.")
