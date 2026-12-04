from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.exc import SQLAlchemyError

from app.agent.planner import ImplementationPlan
from app.api.dependencies import get_services
from app.api.schemas import (
    EngineeringTaskRequest,
    ExecutionHistoryItem,
    ExperimentCreateRequest,
    ExperimentResponse,
    ExperimentStatusRequest,
    HealthResponse,
    IssueSubmissionRequest,
    IssueSubmissionResponse,
    OptimizationRequest,
    OptimizationResponse,
    PatchGenerationResponse,
    PlanningRequest,
    PlanningResponse,
    PublicTask,
    PublicVerificationReport,
    PublicWorktree,
    QueuedTaskRequest,
    QueueRunRequest,
    QueueRunResponse,
    QueueTaskResponse,
    RecoveryAttemptCreate,
    RecoveryAttemptResponse,
    RecoveryExecutionRequest,
    RecoveryExecutionResponse,
    RecoveryStateResponse,
    RepositoryInspectionRequest,
    RepositoryInspectionResponse,
    TaskEvidenceResponse,
    TaskExecutionResponse,
    TaskGenerationProviderStatus,
    TaskId,
    VerificationCheckHistory,
    VerificationHistoryItem,
    VerificationRequest,
    WorkerStatusResponse,
)
from app.models.task import (
    EngineeringTask,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    VerificationReport,
)
from app.services.container import AppServices
from app.services.execution_service import TaskExecutionError
from app.services.optimization_service import OptimizationResult
from app.vgro.fingerprint import evaluation_fingerprint
from app.vgro.models import (
    VGRODecisionResult,
    VGROEvidence,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _public_task(task: EngineeringTask) -> PublicTask:
    return PublicTask(
        task_id=task.task_id,
        title=task.title,
        description=task.description,
        repository_name=Path(task.repository_path).name,
        status=task.status,
        base_commit_sha=task.base_commit_sha,
        created_at=task.created_at,
        metadata={
            key: value
            for key, value in task.metadata.items()
            if key in {"worktree_created", "patch_artifact_id", "task_generation"}
        },
    )


def _public_verification(report: VerificationReport) -> PublicVerificationReport:
    return PublicVerificationReport(
        task_id=report.task_id,
        status=report.status,
        summary=report.summary,
        generated_at=report.generated_at,
        checks=[
            VerificationCheckHistory(
                check_id=check.check_id,
                check_name=check.check_name,
                status=check.status,
                mandatory=check.mandatory,
                exit_code=check.exit_code,
                failure_classification=check.failure_classification,
            )
            for check in report.checks
        ],
        docker_available=report.docker_available,
        image_available=report.image_available,
    )


def _required_budgets(evidence: VGROEvidence) -> tuple[int, int]:
    retry_budget = evidence.remaining_retry_budget
    repair_budget = evidence.remaining_repair_budget
    if retry_budget is None or repair_budget is None:
        raise RuntimeError("Persistent recovery-budget evidence is unavailable.")
    return retry_budget, repair_budget


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="ASEP")


@router.get("/readyz", response_model=HealthResponse)
def readiness(
    services: Annotated[AppServices, Depends(get_services)],
) -> HealthResponse:
    try:
        services.database.health_check()
    except SQLAlchemyError as exc:
        logger.exception("Database readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    return HealthResponse(status="ready", service="ASEP")


@router.get(
    "/api/v1/task-generation/provider",
    response_model=TaskGenerationProviderStatus,
)
def task_generation_provider_status(
    services: Annotated[AppServices, Depends(get_services)],
) -> TaskGenerationProviderStatus:
    available, message = services.task_generation_provider.availability()
    return TaskGenerationProviderStatus(
        provider_id=services.task_generation_provider.provider_id,
        provider_version=str(
            getattr(services.task_generation_provider, "provider_version", "adapter-v1")
        ),
        model_id=getattr(services.task_generation_provider, "model_id", None),
        available=available,
        message=message,
    )


@router.post("/api/v1/issues", response_model=IssueSubmissionResponse)
def submit_issue(
    payload: IssueSubmissionRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> IssueSubmissionResponse:
    return IssueSubmissionResponse(issue=services.issue_service.submit(payload.to_issue()))


@router.post("/api/v1/repositories/inspect", response_model=RepositoryInspectionResponse)
def inspect_repository(
    payload: RepositoryInspectionRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> RepositoryInspectionResponse:
    try:
        repository = services.repository_inspector.inspect(payload.repository_path)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository was not found or is inaccessible.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Repository path is invalid or outside the configured allowed directories.",
        ) from exc
    return RepositoryInspectionResponse(repository=repository)


@router.post("/api/v1/agent/plan", response_model=PlanningResponse)
def generate_plan(
    payload: PlanningRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> PlanningResponse:
    issue = payload.to_issue()
    try:
        repository = services.repository_inspector.inspect(payload.repository_path)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository was not found or is inaccessible.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Repository path is invalid or outside the configured allowed directories.",
        ) from exc
    plan = ImplementationPlan.model_validate(services.provider.generate_plan(issue, repository))
    return PlanningResponse(issue=issue.model_dump(), repository=repository, plan=plan.model_dump())


@router.post("/api/v1/agent/patch", response_model=PatchGenerationResponse)
def generate_patch(
    payload: EngineeringTaskRequest,
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
) -> PatchGenerationResponse:
    issue = payload.to_issue()
    repository_path = payload.repository_path
    try:
        services.repository_inspector.inspect(repository_path)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository was not found or is inaccessible.",
        ) from exc

    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Repository path is invalid or outside the configured allowed directories.",
        ) from exc

    task = services.task_service.create_task(
        issue.title, issue.description, repository_path, request.state.user_id
    )
    try:
        worktree = services.worktree_manager.create_worktree(repository_path, task.task_id)
        services.task_service.store_worktree(task.task_id, worktree)
        task = services.task_service.update_task(
            task.task_id,
            worktree_path=worktree.worktree_path,
            base_commit_sha=worktree.base_commit_sha,
            status=LifecycleStatus.WORKTREE_READY,
            metadata={"worktree_created": True},
        )
        patch = services.patch_service.generate_patch(issue, task)
        patch = services.task_service.store_patch(task.task_id, patch)
        task = services.task_service.update_task(
            task.task_id, status=LifecycleStatus.PATCH_GENERATED
        )
        task = services.task_service.update_task(
            task.task_id,
            status=LifecycleStatus.PATCH_APPLIED,
            metadata={"patch_artifact_id": patch.patch_id, "worktree_created": True},
        )
        return PatchGenerationResponse(
            task_id=task.task_id,
            status=task.status,
            task=_public_task(task),
            patch=patch,
        )
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        logger.exception("Patch generation failed for task %s", task.task_id)
        current_task = services.task_service.get_task(task.task_id)
        failed_status = (
            LifecycleStatus.REJECTED
            if "rejected" in str(exc).casefold()
            else LifecycleStatus.FAILED
        )
        if current_task.status not in {
            LifecycleStatus.FAILED,
            LifecycleStatus.REJECTED,
        }:
            services.task_service.update_task(
                task.task_id,
                status=failed_status,
                metadata={
                    "failure": str(exc),
                    "worktree_created": current_task.worktree_path is not None,
                },
            )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "task_id": task.task_id,
                "error": "Patch generation failed. The task status records the outcome.",
            },
        ) from exc


@router.post("/api/v1/tasks/execute", response_model=TaskExecutionResponse)
def execute_task(
    payload: EngineeringTaskRequest,
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
) -> TaskExecutionResponse:
    try:
        result = services.execution_service.execute(
            payload.to_issue(), owner_id=request.state.user_id
        )
    except TaskExecutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"task_id": exc.task_id, "error": str(exc)},
        ) from exc
    task = result.task
    recovery = result.recovery
    return TaskExecutionResponse(
        task_id=task.task_id,
        status=task.status,
        task=_public_task(task),
        plan=result.plan,
        patch=result.patch,
        verification=_public_verification(result.verification) if result.verification else None,
        latest_vgro_decision=result.decision,
        recovery=(
            RecoveryExecutionResponse(
                task_id=recovery.task_id,
                correlation_id=recovery.correlation_id,
                attempts=[
                    RecoveryAttemptResponse.model_validate(attempt.model_dump())
                    for attempt in recovery.attempts
                ],
                latest_decision=recovery.latest_decision,
                stop_reason=recovery.stop_reason,
            )
            if recovery
            else None
        ),
        final_outcome=result.final_outcome,
    )


@router.post(
    "/api/v1/verification/run",
    response_model=PublicVerificationReport,
)
def run_verification(
    payload: VerificationRequest,
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
) -> PublicVerificationReport:
    try:
        task = services.task_service.get_task(payload.task_id)
        worktree = services.task_service.get_worktree(payload.task_id)
        patch = services.task_service.get_patch(payload.task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if task.owner_id != request.state.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task was not found.")
    if task.status != LifecycleStatus.PATCH_APPLIED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Task must have an applied patch before verification.",
        )

    services.task_service.update_task(task.task_id, status=LifecycleStatus.VERIFYING)
    try:
        report = services.verification_service.run_verification(
            task.task_id, worktree.worktree_path, patch
        )
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        logger.exception("Verification failed unexpectedly for task %s", task.task_id)
        report = VerificationReport(
            task_id=task.task_id,
            status=ReportStatus.INCOMPLETE,
            summary="Verification could not be completed due to an internal execution error.",
            docker_available=False,
            image_available=False,
        )
    report = services.task_service.store_verification_report(task.task_id, report)
    services.task_service.update_task(task.task_id, status=LifecycleStatus(report.status.value))
    return _public_verification(report)


@router.post(
    "/api/v1/tasks/{task_id}/optimize",
    response_model=OptimizationResponse,
)
def optimize_task(
    task_id: TaskId,
    payload: OptimizationRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> OptimizationResponse:
    try:
        task = services.task_service.get_task(task_id)
        worktree = services.task_service.get_worktree(task_id)
        report = services.task_service.get_verification_report(task_id)
        decision = services.task_service.get_latest_vgro_decision(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if decision.decision.value != "OPTIMIZE":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="VGRO has not authorized optimization for this task.",
        )
    experiment_metadata = {
        "benchmark_executable": payload.benchmark_command[0],
        "benchmark_command_sha256": hashlib.sha256(
            json.dumps(payload.benchmark_command, separators=(",", ":")).encode()
        ).hexdigest(),
        "timeout_seconds": payload.timeout_seconds,
    }
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "task_id": task_id,
                "decision": decision.evaluation_fingerprint,
                "metadata": experiment_metadata,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    experiment = services.task_service.create_experiment(
        task_id, "task-optimization", experiment_metadata, fingerprint
    )
    services.task_service.update_experiment(task_id, experiment.experiment_id, "RUNNING")
    baseline = None
    try:
        baseline = services.worktree_manager.create_worktree(
            task.repository_path, f"task-{uuid.uuid4().hex}"
        )
        result: OptimizationResult = services.optimization_service.compare(
            baseline.worktree_path,
            worktree.worktree_path,
            payload.benchmark_command,
            report,
            timeout_seconds=payload.timeout_seconds,
        )
        services.task_service.update_experiment(task_id, experiment.experiment_id, "COMPLETED")
        return OptimizationResponse(
            task_id=task_id,
            experiment=asdict(
                services.task_service.get_experiment(task_id, experiment.experiment_id)
            ),
            result=result.model_dump(mode="json"),
        )
    except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        services.task_service.update_experiment(task_id, experiment.experiment_id, "FAILED")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Optimization could not be completed safely.",
        ) from exc
    finally:
        if baseline is not None:
            services.worktree_manager.cleanup_worktree(baseline)


@router.get("/api/v1/tasks", response_model=list[PublicTask])
def list_tasks(
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[PublicTask]:
    tasks = services.task_service.all_tasks(owner_id=request.state.user_id)
    return [_public_task(task) for task in list(tasks)[offset : offset + limit]]


@router.post("/api/v1/tasks/queue", response_model=QueueTaskResponse, status_code=201)
def enqueue_task(
    payload: QueuedTaskRequest,
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
) -> QueueTaskResponse:
    try:
        task = services.task_service.create_queued_task(
            payload.title,
            payload.description,
            payload.repository_path,
            request.state.user_id,
            payload.priority,
            payload.depends_on,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return QueueTaskResponse(
        task_id=task.task_id,
        title=task.title,
        status=task.status,
        queue_state=task.queue_state,
        priority=task.queue_priority,
        cancellation_requested=task.cancellation_requested,
        created_at=task.created_at,
    )


@router.get("/api/v1/queue", response_model=list[QueueTaskResponse])
def list_queue(
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    queue_state: str | None = Query(default=None, max_length=32),
) -> list[QueueTaskResponse]:
    allowed_states = {
        "QUEUED",
        "WAITING_DEPENDENCY",
        "CLAIMED",
        "RUNNING",
        "RECOVERING",
        "WAITING_APPROVAL",
        "COMPLETED",
        "FAILED",
        "CANCEL_REQUESTED",
        "CANCELLED",
    }
    if queue_state is not None and queue_state not in allowed_states:
        raise HTTPException(status_code=422, detail="Unknown queue state.")
    tasks = services.task_service.list_queue(request.state.user_id, limit, offset, queue_state)
    return [
        QueueTaskResponse(
            task_id=task.task_id,
            title=task.title,
            status=task.status,
            queue_state=task.queue_state,
            priority=task.queue_priority,
            cancellation_requested=task.cancellation_requested,
            created_at=task.created_at,
        )
        for task in tasks
    ]


@router.post("/api/v1/queue/run-next", response_model=QueueRunResponse)
def run_next_queued_task(
    payload: QueueRunRequest,
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
) -> QueueRunResponse:
    owner_id = request.state.user_id
    worker_hash = hashlib.sha256(owner_id.encode()).hexdigest()[:16]
    worker_id = f"u-{worker_hash}-{payload.worker_id}"
    settings = request.app.state.settings
    try:
        result = services.execution_service.run_next(
            owner_id,
            worker_id,
            settings.queue_max_concurrency,
            settings.queue_max_per_repository,
            payload.capacity,
        )
    except TaskExecutionError as exc:
        raise HTTPException(
            status_code=422,
            detail={"task_id": exc.task_id, "error": str(exc)},
        ) from exc
    if result is None:
        return QueueRunResponse(claimed=False, worker_id=worker_id)
    task = services.task_service.get_task(result.task.task_id)
    return QueueRunResponse(
        claimed=True,
        worker_id=worker_id,
        task_id=task.task_id,
        status=task.status,
        queue_state=task.queue_state,
        final_outcome=result.final_outcome,
    )


@router.get("/api/v1/workers", response_model=list[WorkerStatusResponse])
def list_workers(
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
) -> list[WorkerStatusResponse]:
    return [
        WorkerStatusResponse.model_validate(worker)
        for worker in services.task_service.list_workers(request.state.user_id)
    ]


@router.get("/api/v1/tasks/{task_id}", response_model=PublicTask)
def get_task(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
) -> PublicTask:
    try:
        task = services.task_service.get_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _public_task(task)


@router.post("/api/v1/tasks/{task_id}/cancel", response_model=QueueTaskResponse)
def cancel_task(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
    request: Request,
) -> QueueTaskResponse:
    try:
        task = services.task_service.request_cancellation(task_id, request.state.user_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Task was not found.") from exc
    return QueueTaskResponse(
        task_id=task.task_id,
        title=task.title,
        status=task.status,
        queue_state=task.queue_state,
        priority=task.queue_priority,
        cancellation_requested=task.cancellation_requested,
        created_at=task.created_at,
    )


@router.get(
    "/api/v1/tasks/{task_id}/evidence",
    response_model=TaskEvidenceResponse,
)
def get_task_evidence(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
) -> TaskEvidenceResponse:
    try:
        task = services.task_service.get_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    try:
        worktree = services.task_service.get_worktree(task_id)
    except KeyError:
        worktree = None
    try:
        patch = services.task_service.get_patch(task_id)
    except KeyError:
        patch = None
    try:
        report = services.task_service.get_verification_report(task_id)
    except KeyError:
        report = None
    try:
        decision = services.task_service.get_latest_vgro_decision(task_id)
    except KeyError:
        decision = None
    return TaskEvidenceResponse(
        task=_public_task(task),
        worktree=PublicWorktree.from_record(worktree) if worktree else None,
        patch=patch,
        verification=_public_verification(report) if report else None,
        latest_vgro_decision=decision,
    )


@router.get(
    "/api/v1/tasks/{task_id}/executions",
    response_model=list[ExecutionHistoryItem],
)
def get_execution_history(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[ExecutionHistoryItem]:
    try:
        attempts = services.task_service.list_execution_attempts(task_id, limit, offset)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [
        ExecutionHistoryItem(
            execution_id=attempt.execution_id,
            task_id=attempt.task_id,
            attempt_number=attempt.attempt_number,
            status=attempt.status,
            started_at=attempt.started_at,
            heartbeat_at=attempt.heartbeat_at,
            lease_expires_at=attempt.lease_expires_at,
            finished_at=attempt.finished_at,
        )
        for attempt in attempts
    ]


@router.post(
    "/api/v1/tasks/{task_id}/evaluate",
    response_model=VGRODecisionResult,
)
def evaluate_task(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
) -> VGRODecisionResult:
    try:
        evidence = services.task_service.get_vgro_evidence(task_id, services.vgro_policy)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    retry_budget, repair_budget = _required_budgets(evidence)
    decision = services.vgro_engine.evaluate(evidence, services.vgro_policy)
    decision = decision.model_copy(
        update={
            "remaining_retry_budget": retry_budget,
            "remaining_repair_budget": repair_budget,
            "evaluation_fingerprint": evaluation_fingerprint(
                evidence, services.vgro_policy, retry_budget, repair_budget
            ),
        }
    )
    decision = services.task_service.store_vgro_decision(task_id, decision)
    return decision


@router.get(
    "/api/v1/tasks/{task_id}/decision",
    response_model=VGRODecisionResult,
)
def get_latest_vgro_decision(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
) -> VGRODecisionResult:
    try:
        return services.task_service.get_latest_vgro_decision(task_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get(
    "/api/v1/tasks/{task_id}/patches",
    response_model=list[PatchArtifact],
)
def get_patch_history(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[PatchArtifact]:
    try:
        patches = services.task_service.list_patches(task_id, limit, offset)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return patches


@router.get(
    "/api/v1/tasks/{task_id}/verification-history",
    response_model=list[VerificationHistoryItem],
)
def get_verification_history(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[VerificationHistoryItem]:
    try:
        reports = services.task_service.list_verification_reports(task_id, limit, offset)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [
        VerificationHistoryItem(
            report_id=report.report_id,
            sequence=report.sequence,
            task_id=report.task_id,
            status=report.status,
            summary=report.summary,
            generated_at=report.generated_at,
            checks=[
                VerificationCheckHistory(
                    check_id=check.check_id,
                    check_name=check.check_name,
                    status=check.status,
                    mandatory=check.mandatory,
                    exit_code=check.exit_code,
                    failure_classification=check.failure_classification,
                )
                for check in report.checks
            ],
        )
        for report in reports
    ]


@router.get(
    "/api/v1/tasks/{task_id}/decisions",
    response_model=list[VGRODecisionResult],
)
def get_vgro_decision_history(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[VGRODecisionResult]:
    try:
        return services.task_service.list_vgro_decisions(task_id, limit, offset)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/api/v1/tasks/{task_id}/recovery",
    response_model=RecoveryStateResponse,
)
def get_recovery_state(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> RecoveryStateResponse:
    try:
        remaining_retry, remaining_repair = services.task_service.get_budget(
            task_id, services.vgro_policy
        )
        attempts = services.task_service.list_recovery_attempts(task_id, limit, offset)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return RecoveryStateResponse(
        task_id=task_id,
        remaining_retry_budget=remaining_retry,
        remaining_repair_budget=remaining_repair,
        attempts=[
            RecoveryAttemptResponse.model_validate(attempt.model_dump()) for attempt in attempts
        ],
    )


@router.post(
    "/api/v1/tasks/{task_id}/recovery/execute",
    response_model=RecoveryExecutionResponse,
)
def execute_recovery(
    task_id: TaskId,
    payload: RecoveryExecutionRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> RecoveryExecutionResponse:
    try:
        result = services.recovery_orchestrator.execute(task_id, payload.attempt_type)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recovery could not be completed because a required service is unavailable.",
        ) from exc
    return RecoveryExecutionResponse.model_validate(result.model_dump())


@router.post(
    "/api/v1/tasks/{task_id}/recovery-attempts",
    response_model=RecoveryExecutionResponse,
    deprecated=True,
)
def create_recovery_attempt(
    task_id: TaskId,
    payload: RecoveryAttemptCreate,
    services: Annotated[AppServices, Depends(get_services)],
) -> RecoveryExecutionResponse:
    if payload.previous_decision.value != payload.attempt_type.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested recovery type does not match the supplied decision.",
        )
    try:
        result = services.recovery_orchestrator.execute(task_id, payload.attempt_type)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recovery could not be completed because a required service is unavailable.",
        ) from exc
    return RecoveryExecutionResponse.model_validate(result.model_dump())


@router.post(
    "/api/v1/tasks/{task_id}/experiments",
    response_model=ExperimentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_experiment(
    task_id: TaskId,
    payload: ExperimentCreateRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> ExperimentResponse:
    try:
        evidence = services.task_service.get_vgro_evidence(task_id, services.vgro_policy)
        retry_budget, repair_budget = _required_budgets(evidence)
        experiment = services.task_service.create_experiment(
            task_id,
            payload.name,
            payload.metadata,
            evaluation_fingerprint(evidence, services.vgro_policy, retry_budget, repair_budget),
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    return ExperimentResponse.model_validate(experiment.__dict__)


@router.get(
    "/api/v1/tasks/{task_id}/experiments",
    response_model=list[ExperimentResponse],
)
def list_experiments(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[ExperimentResponse]:
    try:
        return [
            ExperimentResponse.model_validate(item.__dict__)
            for item in services.task_service.list_experiments(task_id, limit, offset)
        ]
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/api/v1/tasks/{task_id}/experiments/{experiment_id}",
    response_model=ExperimentResponse,
)
def get_experiment(
    task_id: TaskId,
    experiment_id: str,
    services: Annotated[AppServices, Depends(get_services)],
) -> ExperimentResponse:
    try:
        item = services.task_service.get_experiment(task_id, experiment_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ExperimentResponse.model_validate(item.__dict__)


@router.patch(
    "/api/v1/tasks/{task_id}/experiments/{experiment_id}",
    response_model=ExperimentResponse,
)
def update_experiment(
    task_id: TaskId,
    experiment_id: str,
    payload: ExperimentStatusRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> ExperimentResponse:
    try:
        item = services.task_service.update_experiment(task_id, experiment_id, payload.status)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return ExperimentResponse.model_validate(item.__dict__)
