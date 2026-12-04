from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, Field, field_validator

from app.models.issue import IssueCreate, IssueRecord, RepositoryInspectionResult
from app.models.task import (
    CheckStatus,
    FailureClassification,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    WorktreeRecord,
)
from app.vgro.models import (
    RecoveryAttemptStatus,
    VGROAttemptType,
    VGRODecision,
    VGRODecisionResult,
    VGROReasonCode,
)

TaskId = Annotated[str, Field(pattern=r"^task-[0-9a-f]{32}$")]


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str = "ASEP"


class IssueSubmissionRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=10, max_length=12000)
    repository_path: str | None = None
    tags: list[str] = Field(default_factory=list)

    def to_issue(self) -> IssueCreate:
        return IssueCreate(
            title=self.title,
            description=self.description,
            repository_path=self.repository_path,
            tags=self.tags,
        )


class IssueSubmissionResponse(BaseModel):
    issue: IssueRecord


class RepositoryInspectionRequest(BaseModel):
    repository_path: str = Field(..., min_length=1)


class RepositoryInspectionResponse(BaseModel):
    repository: RepositoryInspectionResult


class PlanningRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=10, max_length=12000)
    repository_path: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)

    def to_issue(self) -> IssueCreate:
        return IssueCreate(
            title=self.title,
            description=self.description,
            repository_path=self.repository_path,
            tags=self.tags,
        )


class PlanningResponse(BaseModel):
    issue: dict[str, Any]
    repository: RepositoryInspectionResult
    plan: dict[str, Any]


class EngineeringTaskRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=10, max_length=12000)
    repository_path: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)

    def to_issue(self) -> IssueCreate:
        return IssueCreate(
            title=self.title,
            description=self.description,
            repository_path=self.repository_path,
            tags=self.tags,
        )


class QueuedTaskRequest(EngineeringTaskRequest):
    priority: int = Field(default=0, ge=-1000, le=1000)
    depends_on: list[TaskId] = Field(default_factory=list, max_length=100)


class QueueRunRequest(BaseModel):
    worker_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")
    capacity: int = Field(default=1, ge=1, le=16)


class PatchGenerationResponse(BaseModel):
    task_id: TaskId
    status: LifecycleStatus
    task: PublicTask
    patch: PatchArtifact


class TaskExecutionResponse(BaseModel):
    task_id: TaskId
    status: LifecycleStatus
    task: PublicTask
    plan: dict[str, Any] = Field(default_factory=dict)
    patch: PatchArtifact | None = None
    verification: PublicVerificationReport | None = None
    latest_vgro_decision: VGRODecisionResult | None = None
    recovery: RecoveryExecutionResponse | None = None
    final_outcome: str


class TaskGenerationProviderStatus(BaseModel):
    provider_id: str
    provider_version: str
    model_id: str | None = None
    available: bool
    message: str


class VerificationRequest(BaseModel):
    task_id: TaskId


class OptimizationRequest(BaseModel):
    benchmark_command: list[str] = Field(min_length=1, max_length=16)
    timeout_seconds: float = Field(default=120, gt=0, le=600)


class OptimizationResponse(BaseModel):
    task_id: TaskId
    experiment: dict[str, Any]
    result: dict[str, Any]


class PublicTask(BaseModel):
    task_id: TaskId
    title: str
    description: str
    repository_name: str
    status: LifecycleStatus
    base_commit_sha: str | None = None
    created_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class QueueTaskResponse(BaseModel):
    task_id: TaskId
    title: str
    status: LifecycleStatus
    queue_state: str
    priority: int
    cancellation_requested: bool
    created_at: datetime


class WorkerStatusResponse(BaseModel):
    worker_id: str
    capacity: int
    active: bool
    last_heartbeat_at: datetime


class QueueRunResponse(BaseModel):
    claimed: bool
    worker_id: str
    task_id: TaskId | None = None
    status: LifecycleStatus | None = None
    queue_state: str | None = None
    final_outcome: str | None = None


class PublicWorktree(BaseModel):
    task_id: TaskId
    repository_name: str
    base_commit_sha: str
    created_at: datetime
    dirty_repository: bool
    cleanup_completed: bool

    @classmethod
    def from_record(cls, record: WorktreeRecord) -> PublicWorktree:
        return cls(
            task_id=record.task_id,
            repository_name=Path(record.original_repository_path).name,
            base_commit_sha=record.base_commit_sha,
            created_at=record.created_at,
            dirty_repository=record.dirty_repository,
            cleanup_completed=record.cleanup_completed,
        )


class TaskEvidenceResponse(BaseModel):
    task: PublicTask
    worktree: PublicWorktree | None = None
    patch: PatchArtifact | None = None
    verification: PublicVerificationReport | None = None
    latest_vgro_decision: VGRODecisionResult | None = None


class ExecutionHistoryItem(BaseModel):
    execution_id: str
    task_id: TaskId
    attempt_number: int
    status: str
    started_at: datetime
    heartbeat_at: datetime
    lease_expires_at: datetime
    finished_at: datetime | None


class VerificationCheckHistory(BaseModel):
    check_id: str
    check_name: str
    status: CheckStatus
    mandatory: bool
    exit_code: int | None
    failure_classification: FailureClassification


class VerificationHistoryItem(BaseModel):
    report_id: str | None
    sequence: int
    task_id: TaskId
    status: ReportStatus
    summary: str
    generated_at: datetime
    checks: list[VerificationCheckHistory]


class PublicVerificationReport(BaseModel):
    task_id: TaskId
    status: ReportStatus
    summary: str
    generated_at: datetime
    checks: list[VerificationCheckHistory]
    docker_available: bool
    image_available: bool


class RecoveryAttemptCreate(BaseModel):
    attempt_type: VGROAttemptType
    previous_decision: VGRODecision
    triggering_reason_codes: list[VGROReasonCode] = Field(min_length=1)


class RecoveryAttemptResponse(BaseModel):
    attempt_id: str | None
    task_id: TaskId
    attempt_number: int
    attempt_type: VGROAttemptType
    previous_decision: VGRODecision
    triggering_reason_codes: list[VGROReasonCode]
    result: RecoveryAttemptStatus
    timestamp: datetime
    authorizing_decision_id: str | None = None
    correlation_id: str
    provider_id: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    original_patch_id: str | None = None
    resulting_patch_id: str | None = None
    verification_report_id: str | None = None
    subsequent_decision_id: str | None = None
    failure_reason: str | None = None
    remaining_retry_budget: int
    remaining_repair_budget: int


class RecoveryExecutionRequest(BaseModel):
    attempt_type: VGROAttemptType | None = None


class RecoveryExecutionResponse(BaseModel):
    task_id: TaskId
    correlation_id: str
    attempts: list[RecoveryAttemptResponse]
    latest_decision: VGRODecisionResult | None
    stop_reason: str


class RecoveryStateResponse(BaseModel):
    task_id: TaskId
    remaining_retry_budget: int
    remaining_repair_budget: int
    attempts: list[RecoveryAttemptResponse]


class ExperimentCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        forbidden = {"password", "secret", "token", "credential", "api_key", "private_key"}

        def inspect_value(item: Any) -> None:
            if isinstance(item, dict):
                for key, nested in item.items():
                    if any(term in str(key).casefold() for term in forbidden):
                        raise ValueError(
                            "Experiment metadata must not contain credentials or secrets."
                        )
                    inspect_value(nested)
            elif isinstance(item, list):
                for nested in item:
                    inspect_value(nested)

        inspect_value(value)
        if len(str(value).encode("utf-8")) > 16_384:
            raise ValueError("Experiment metadata exceeds the 16 KiB limit.")
        return value


class ExperimentStatusRequest(BaseModel):
    status: str = Field(pattern=r"^(RUNNING|COMPLETED|FAILED|CANCELLED)$")


class ExperimentResponse(BaseModel):
    experiment_id: str
    task_id: TaskId
    name: str
    status: str
    metadata: dict[str, Any]
    evaluation_fingerprint: str
    created_at: datetime
    completed_at: datetime | None
