from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.agent.planner import ImplementationPlan
from app.api.dependencies import get_services
from app.api.schemas import (
    EngineeringTaskRequest,
    HealthResponse,
    IssueSubmissionRequest,
    IssueSubmissionResponse,
    PatchGenerationResponse,
    PlanningRequest,
    PlanningResponse,
    PublicTask,
    PublicWorktree,
    RepositoryInspectionRequest,
    RepositoryInspectionResponse,
    TaskEvidenceResponse,
    TaskExecutionResponse,
    TaskId,
    VerificationRequest,
)
from app.models.task import (
    EngineeringTask,
    LifecycleStatus,
    ReportStatus,
    VerificationReport,
)
from app.services.container import AppServices
from app.vgro.models import (
    RecoveryAttemptRequest,
    RecoveryAttemptStatus,
    VGROAttemptType,
    VGRODecision,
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
            if key
            in {
                "worktree_created",
                "patch_artifact_id",
                "provider_id",
                "provider_version",
                "model_id",
                "provider_available",
                "execution_stage",
                "proposal_status",
                "failure_category",
                "failure",
                "context_sha256",
                "generation_duration_ms",
                "proposal_explanation",
                "verification_status",
                "vgro_decision",
            }
        },
    )


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="ASEP")


@router.get("/api/v1/task-generation/status")
def task_generation_status(
    services: Annotated[AppServices, Depends(get_services)],
) -> dict[str, str | bool]:
    return services.task_generation_provider.availability()


@router.get("/api/v1/system/status")
def system_status(
    services: Annotated[AppServices, Depends(get_services)],
) -> dict[str, object]:
    docker = services.verification_service.docker_service
    available = docker.is_available()
    try:
        with services.database.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        database_status = "available"
    except SQLAlchemyError:
        database_status = "unavailable"
    return {
        "provider": services.task_generation_provider.availability(),
        "docker_available": available,
        "verification_image_available": available and docker.image_available(),
        "database": database_status,
    }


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
    plan = ImplementationPlan.model_validate(
        services.provider.generate_plan(issue, repository)
    )
    return PlanningResponse(issue=issue.model_dump(), repository=repository, plan=plan.model_dump())


@router.post("/api/v1/agent/patch", response_model=PatchGenerationResponse)
def generate_patch(
    payload: EngineeringTaskRequest,
    services: Annotated[AppServices, Depends(get_services)],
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
        issue.title, issue.description, repository_path
    )
    try:
        worktree = services.worktree_manager.create_worktree(repository_path, task.task_id)
        services.task_service.store_worktree(task.task_id, worktree)
        task = services.task_service.update_task(
            task.task_id,
            worktree_path=worktree.worktree_path,
            base_commit_sha=worktree.base_commit_sha,
            status=LifecycleStatus.WORKTREE_READY,
            metadata={
                "worktree_created": True,
                "provider_id": services.task_generation_provider.identity,
                "provider_version": services.task_generation_provider.version,
                "model_id": services.task_generation_provider.model,
                "provider_available": bool(
                    services.task_generation_provider.availability().get("available", False)
                ),
                "execution_stage": "proposal_generation",
            },
        )
        patch = services.patch_service.generate_patch(issue, task)
        task = services.task_service.store_applied_patch(
            task.task_id,
            metadata={
                "patch_artifact_id": patch.patch_id,
                "worktree_created": True,
                "provider_id": patch.provider_id,
                "provider_version": patch.provider_version,
                "model_id": patch.model_id,
                "provider_available": True,
                "execution_stage": "patch_applied",
                "proposal_status": "accepted",
                "context_sha256": patch.context_sha256,
                "generation_duration_ms": patch.generation_duration_ms,
                "proposal_explanation": patch.explanation,
            },
            patch=patch,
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
        logger.error(
            "Patch generation failed for task %s (%s).",
            task.task_id,
            getattr(exc, "category", "patch_validation"),
        )
        current_task = services.task_service.get_task(task.task_id)
        failed_status = (
            LifecycleStatus.REJECTED
            if getattr(exc, "category", "") in {"proposal_rejected", "malformed_response"}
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
                    "failure": getattr(exc, "safe_message", "Task generation failed."),
                    "failure_category": getattr(exc, "category", "patch_validation"),
                    "provider_id": services.task_generation_provider.identity,
                    "provider_version": services.task_generation_provider.version,
                    "model_id": services.task_generation_provider.model,
                    "provider_available": bool(
                        services.task_generation_provider.availability().get("available", False)
                    ),
                    "execution_stage": "proposal_rejected"
                    if failed_status == LifecycleStatus.REJECTED
                    else "generation_failed",
                    "proposal_status": "rejected"
                    if failed_status == LifecycleStatus.REJECTED
                    else "not_generated",
                    "context_sha256": getattr(exc, "context_sha256", None),
                    "generation_duration_ms": getattr(exc, "duration_ms", None),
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


@router.post(
    "/api/v1/verification/run",
    response_model=VerificationReport,
)
def run_verification(
    payload: VerificationRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> VerificationReport:
    try:
        task = services.task_service.get_task(payload.task_id)
        worktree = services.task_service.get_worktree(payload.task_id)
        patch = services.task_service.get_patch(payload.task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if task.status != LifecycleStatus.PATCH_APPLIED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Task must have an applied patch before verification.",
        )

    services.task_service.update_task(
        task.task_id,
        status=LifecycleStatus.VERIFYING,
        metadata={**task.metadata, "execution_stage": "verification"},
    )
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
    verifying_task = services.task_service.get_task(task.task_id)
    services.task_service.store_verification_result(
        task.task_id,
        report,
        {
            **verifying_task.metadata,
            "execution_stage": "verification_complete",
            "verification_status": report.status.value,
            "failure": report.summary if report.status != ReportStatus.VERIFIED else None,
            "failure_category": (
                f"verification_{report.status.value.lower()}"
                if report.status != ReportStatus.VERIFIED
                else None
            ),
        },
    )
    return report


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
        patch_history=services.task_service.list_patch_history(task_id),
        verification=report,
        verification_history=services.task_service.list_verification_history(task_id),
        latest_vgro_decision=decision,
        generation_attempts=services.task_service.list_generation_attempts(task_id),
        execution_events=services.task_service.list_execution_events(task_id),
        recovery_attempts=services.recovery_tracker.list_attempts(task_id),
    )


@router.post(
    "/api/v1/tasks/{task_id}/evaluate",
    response_model=VGRODecisionResult,
)
def evaluate_task(
    task_id: TaskId,
    services: Annotated[AppServices, Depends(get_services)],
) -> VGRODecisionResult:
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
        verification = services.task_service.get_verification_report(task_id)
    except KeyError:
        verification = None

    evidence = VGROEvidence(
        task_id=task_id,
        task=task,
        worktree=worktree,
        patch=patch,
        verification=verification,
        recovery_attempts=services.recovery_tracker.list_attempts(task_id),
    )
    decision = services.vgro_engine.evaluate(evidence, services.vgro_policy)
    services.task_service.store_vgro_decision(task_id, decision)
    services.task_service.update_task(
        task_id,
        metadata={
            **task.metadata,
            "execution_stage": "vgro_evaluated",
            "vgro_decision": decision.decision.value,
        },
    )
    return decision


@router.post("/api/v1/tasks/execute", response_model=TaskExecutionResponse)
def execute_task(
    payload: EngineeringTaskRequest,
    services: Annotated[AppServices, Depends(get_services)],
) -> TaskExecutionResponse:
    try:
        patch_response = generate_patch(payload, services)
    except HTTPException as exc:
        if not isinstance(exc.detail, dict) or not isinstance(exc.detail.get("task_id"), str):
            raise
        task_id = exc.detail["task_id"]
        decision = evaluate_task(task_id, services)
        task = services.task_service.get_task(task_id)
        return TaskExecutionResponse(
            task=_public_task(task),
            generation_attempts=services.task_service.list_generation_attempts(task.task_id),
            recovery_attempts=services.recovery_tracker.list_attempts(task.task_id),
            execution_events=services.task_service.list_execution_events(task.task_id),
            latest_vgro_decision=decision,
            failure_explanation=str(task.metadata.get("failure", "Task execution failed.")),
        )

    verification = run_verification(
        VerificationRequest(task_id=patch_response.task_id),
        services,
    )
    decision = evaluate_task(patch_response.task_id, services)
    for _ in range(
        services.vgro_policy.max_retry_attempts + services.vgro_policy.max_repair_attempts
    ):
        if (
            decision.decision not in {VGRODecision.RETRY, VGRODecision.REPAIR}
            or not decision.another_attempt_permitted
        ):
            break
        attempt_type = VGROAttemptType(decision.decision.value)
        attempt_status = RecoveryAttemptStatus.FAILED
        task = services.task_service.get_task(patch_response.task_id)
        try:
            if attempt_type == VGROAttemptType.REPAIR:
                previous_report = services.task_service.get_verification_report(task.task_id)
                failed_checks = [
                    f"{check.check_name}: {check.status.value} "
                    f"({check.failure_classification.value})"
                    for check in previous_report.checks
                    if check.status.value in {"FAIL", "ERROR"}
                ]
                repair_context = (
                    "Original task:\n"
                    f"{payload.description[:9000]}\n\n"
                    "Bounded verification evidence (check names and classifications only):\n"
                    + "\n".join(failed_checks)[:2500]
                )
                repair_issue = payload.to_issue().model_copy(
                    update={"description": repair_context[:12000]}
                )
                repair_patch = services.patch_service.generate_patch(repair_issue, task)
                services.task_service.store_applied_patch(
                    task.task_id,
                    repair_patch,
                    {
                        **task.metadata,
                        "execution_stage": "recovery_patch_applied",
                        "patch_artifact_id": repair_patch.patch_id,
                        "provider_id": repair_patch.provider_id,
                        "provider_version": repair_patch.provider_version,
                        "model_id": repair_patch.model_id,
                        "context_sha256": repair_patch.context_sha256,
                        "generation_duration_ms": repair_patch.generation_duration_ms,
                        "proposal_status": "accepted",
                    },
                    recovery=True,
                )
                patch = repair_patch
            else:
                patch = services.task_service.get_patch(task.task_id)
                services.task_service.update_task(
                    task.task_id,
                    status=LifecycleStatus.PATCH_APPLIED,
                    metadata={
                        **task.metadata,
                        "execution_stage": "recovery_patch_applied",
                        "patch_artifact_id": patch.patch_id,
                        "provider_id": patch.provider_id,
                        "provider_version": patch.provider_version,
                        "model_id": patch.model_id,
                        "context_sha256": patch.context_sha256,
                        "generation_duration_ms": patch.generation_duration_ms,
                        "proposal_status": "accepted",
                    },
                )
            verification = run_verification(
                VerificationRequest(task_id=task.task_id),
                services,
            )
            attempt_status = (
                RecoveryAttemptStatus.SUCCEEDED
                if verification.status == ReportStatus.VERIFIED
                else RecoveryAttemptStatus.FAILED
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
            TypeError,
            subprocess.SubprocessError,
        ) as exc:
            logger.error(
                "Authorized %s attempt failed for task %s (%s).",
                attempt_type.value.lower(),
                task.task_id,
                getattr(exc, "category", "recovery_failed"),
            )
            current_task = services.task_service.get_task(task.task_id)
            services.task_service.update_task(
                task.task_id,
                metadata={
                    **current_task.metadata,
                    "execution_stage": "recovery_failed",
                    "failure": getattr(exc, "safe_message", "Authorized recovery failed."),
                    "failure_category": getattr(exc, "category", "recovery_failed"),
                },
            )
        services.recovery_tracker.record_attempt(
            RecoveryAttemptRequest(
                task_id=task.task_id,
                attempt_type=attempt_type,
                previous_decision=decision.decision,
                triggering_reason_codes=decision.reason_codes,
                result=attempt_status,
            ),
            services.vgro_policy,
        )
        decision = evaluate_task(task.task_id, services)

    task = services.task_service.get_task(patch_response.task_id)
    return TaskExecutionResponse(
        task=_public_task(task),
        patch=services.task_service.get_patch(task.task_id),
        patch_history=services.task_service.list_patch_history(task.task_id),
        verification=verification,
        verification_history=services.task_service.list_verification_history(task.task_id),
        latest_vgro_decision=decision,
        generation_attempts=services.task_service.list_generation_attempts(task.task_id),
        recovery_attempts=services.recovery_tracker.list_attempts(task.task_id),
        execution_events=services.task_service.list_execution_events(task.task_id),
        failure_explanation=task.metadata.get("failure"),
    )


@router.get("/api/v1/tasks", response_model=list[PublicTask])
def list_tasks(
    services: Annotated[AppServices, Depends(get_services)],
) -> list[PublicTask]:
    return [_public_task(task) for task in services.task_service.all_tasks()]


@router.get("/api/v1/metrics")
def execution_metrics(
    services: Annotated[AppServices, Depends(get_services)],
) -> dict[str, object]:
    return services.task_service.metrics()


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
