from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class TaskRecord(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index(
            "ix_tasks_queue_schedule",
            "queue_state",
            "available_at",
            "queue_priority",
            "created_at",
        ),
    )

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    repository_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(128), default="local", nullable=False)
    status: Mapped[str] = mapped_column(String(64), default="CREATED", nullable=False)
    queue_state: Mapped[str] = mapped_column(String(32), default="QUEUED", nullable=False)
    queue_priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cancellation_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    worktree_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    base_commit_sha: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    task_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )

    worktree: Mapped[WorktreeRecordDb | None] = relationship(back_populates="task")
    patches: Mapped[list[PatchArtifactRecord]] = relationship(back_populates="task")
    verifications: Mapped[list[VerificationReportRecord]] = relationship(back_populates="task")
    decisions: Mapped[list[VGRODecisionRecord]] = relationship(back_populates="task")
    experiments: Mapped[list[ExperimentRunRecord]] = relationship(back_populates="task")
    recovery_attempts: Mapped[list[RecoveryAttemptRecord]] = relationship(back_populates="task")
    budget: Mapped[TaskBudgetRecord | None] = relationship(back_populates="task")
    execution_attempts: Mapped[list[ExecutionAttemptRecord]] = relationship(back_populates="task")
    dependencies: Mapped[list[TaskDependencyRecord]] = relationship(
        foreign_keys="TaskDependencyRecord.task_id", back_populates="task"
    )


class ExecutionAttemptRecord(Base):
    __tablename__ = "execution_attempts"
    __table_args__ = (
        UniqueConstraint("task_id", "attempt_number", name="uq_execution_task_attempt"),
        CheckConstraint("attempt_number > 0", name="ck_execution_attempt_positive"),
        CheckConstraint(
            "status IN ('RUNNING', 'COMPLETED', 'FAILED', 'ABANDONED')",
            name="ck_execution_status",
        ),
        Index(
            "uq_execution_active_task",
            "task_id",
            unique=True,
            sqlite_where=text("status = 'RUNNING'"),
            postgresql_where=text("status = 'RUNNING'"),
        ),
        Index("ix_execution_lease_expiry", "status", "lease_expires_at"),
    )

    execution_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    task: Mapped[TaskRecord] = relationship(back_populates="execution_attempts")


class TaskDependencyRecord(Base):
    __tablename__ = "task_dependencies"
    __table_args__ = (
        CheckConstraint("task_id != depends_on_task_id", name="ck_task_dependency_not_self"),
        UniqueConstraint("task_id", "depends_on_task_id", name="uq_task_dependency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    depends_on_task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    task: Mapped[TaskRecord] = relationship(foreign_keys=[task_id], back_populates="dependencies")


class WorkerRecord(Base):
    __tablename__ = "workers"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    capacity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class QueueLockRecord(Base):
    __tablename__ = "queue_locks"

    lock_id: Mapped[str] = mapped_column(String(32), primary_key=True)


class WorktreeRecordDb(Base):
    __tablename__ = "worktrees"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), unique=True, nullable=False)
    original_repository_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    worktree_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    base_commit_sha: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    dirty_repository: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cleanup_completed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    task: Mapped[TaskRecord] = relationship(back_populates="worktree")


class PatchArtifactRecord(Base):
    __tablename__ = "patches"
    __table_args__ = (
        UniqueConstraint("task_id", "version", name="uq_patch_task_version"),
        UniqueConstraint("task_id", "patch_id", name="uq_patch_task_id"),
        CheckConstraint("version > 0", name="ck_patch_version_positive"),
        Index("ix_patches_task_created", "task_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    patch_id: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    patch_sha256: Mapped[str] = mapped_column(String(128), nullable=False)
    patch_size: Mapped[int] = mapped_column(Integer, nullable=False)
    diff: Mapped[str] = mapped_column(Text, nullable=False)
    changed_files: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    file_changes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    changed_file_hashes: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)

    task: Mapped[TaskRecord] = relationship(back_populates="patches")


class VerificationReportRecord(Base):
    __tablename__ = "verification_reports"
    __table_args__ = (
        UniqueConstraint("task_id", "sequence", name="uq_report_task_sequence"),
        CheckConstraint("sequence > 0", name="ck_report_sequence_positive"),
        Index("ix_reports_task_generated", "task_id", "generated_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    docker_available: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    image_available: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    task: Mapped[TaskRecord] = relationship(back_populates="verifications")
    checks: Mapped[list[VerificationCheckRecord]] = relationship(
        back_populates="report", cascade="all, delete-orphan", order_by="VerificationCheckRecord.id"
    )


class VerificationCheckRecord(Base):
    __tablename__ = "verification_checks"
    __table_args__ = (Index("ix_checks_report", "report_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(
        ForeignKey("verification_reports.id", ondelete="CASCADE"), nullable=False
    )
    check_id: Mapped[str] = mapped_column(String(128), nullable=False)
    check_name: Mapped[str] = mapped_column(String(255), nullable=False)
    command: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    failure_classification: Mapped[str] = mapped_column(
        String(64), default="UNKNOWN", nullable=False
    )
    commands: Mapped[list[list[str]]] = mapped_column(JSON, default=list, nullable=False)
    mandatory: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stdout: Mapped[str] = mapped_column(Text, default="", nullable=False)
    stderr: Mapped[str] = mapped_column(Text, default="", nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    report: Mapped[VerificationReportRecord] = relationship(back_populates="checks")


class VGRODecisionRecord(Base):
    __tablename__ = "vgro_decisions"
    __table_args__ = (Index("ix_decisions_task_created", "task_id", "created_at"),)

    decision_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    reason_codes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    evidence_references: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    another_attempt_permitted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    remaining_retry_budget: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    remaining_repair_budget: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    human_approval_required: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    evaluation_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    task: Mapped[TaskRecord] = relationship(back_populates="decisions")


class RecoveryAttemptRecord(Base):
    __tablename__ = "recovery_attempts"
    __table_args__ = (
        UniqueConstraint("task_id", "attempt_number", name="uq_attempt_task_number"),
        CheckConstraint("attempt_number > 0", name="ck_attempt_number_positive"),
        CheckConstraint("remaining_retry_budget >= 0", name="ck_attempt_retry_nonnegative"),
        CheckConstraint("remaining_repair_budget >= 0", name="ck_attempt_repair_nonnegative"),
        Index("ix_attempts_task_timestamp", "task_id", "timestamp"),
        Index(
            "uq_attempt_authorizing_decision",
            "task_id",
            "authorizing_decision_id",
            unique=True,
        ),
        Index(
            "uq_attempt_active_task",
            "task_id",
            unique=True,
            sqlite_where=text("result = 'STARTED'"),
            postgresql_where=text("result = 'STARTED'"),
        ),
    )

    attempt_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_type: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_decision: Mapped[str] = mapped_column(String(32), nullable=False)
    triggering_reason_codes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    authorizing_decision_id: Mapped[str | None] = mapped_column(
        ForeignKey("vgro_decisions.decision_id"), nullable=True
    )
    correlation_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    provider_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    original_patch_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resulting_patch_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verification_report_id: Mapped[str | None] = mapped_column(
        ForeignKey("verification_reports.report_id"), nullable=True
    )
    subsequent_decision_id: Mapped[str | None] = mapped_column(
        ForeignKey("vgro_decisions.decision_id"), nullable=True
    )
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    remaining_retry_budget: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    remaining_repair_budget: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    task: Mapped[TaskRecord] = relationship(back_populates="recovery_attempts")


class TaskBudgetRecord(Base):
    __tablename__ = "task_budgets"
    __table_args__ = (
        CheckConstraint("retry_remaining >= 0", name="ck_budget_retry_nonnegative"),
        CheckConstraint("repair_remaining >= 0", name="ck_budget_repair_nonnegative"),
    )

    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), primary_key=True)
    retry_remaining: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    repair_remaining: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    task: Mapped[TaskRecord] = relationship(back_populates="budget")


class ExperimentRunRecord(Base):
    __tablename__ = "experiments"
    __table_args__ = (Index("ix_experiments_task_created", "task_id", "created_at"),)

    experiment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    experiment_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )
    evaluation_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    task: Mapped[TaskRecord] = relationship(back_populates="experiments")
