from __future__ import annotations

import os
import subprocess
import threading
import uuid
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.agent.base import AIProvider
from app.agent.task_generation import (
    TaskGenerationContext,
    TaskGenerationProvider,
    TaskGenerationResult,
    TaskProposal,
    build_task_context,
    generation_plan,
    task_proposal_as_patch,
)
from app.models.issue import IssueCreate
from app.models.task import (
    EngineeringTask,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    VerificationReport,
)
from app.observability import span
from app.repository.inspector import RepositoryInspector
from app.services.patch_service import PatchGenerationService
from app.services.recovery_orchestrator import (
    RecoveryExecutionResult,
    RecoveryOrchestrator,
)
from app.services.task_service import TaskService
from app.services.verification_service import VerificationService
from app.services.worktree_manager import WorktreeManager
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.fingerprint import evaluation_fingerprint
from app.vgro.models import VGRODecisionResult, VGROPolicy


class TaskExecutionError(RuntimeError):
    """A task was created but could not complete its safe execution pipeline."""

    def __init__(self, task_id: str, message: str) -> None:
        super().__init__(message)
        self.task_id = task_id


class TaskExecutionResult(BaseModel):
    task: EngineeringTask
    plan: dict[str, Any] = Field(default_factory=dict)
    patch: PatchArtifact | None = None
    verification: VerificationReport | None = None
    decision: VGRODecisionResult | None = None
    recovery: RecoveryExecutionResult | None = None
    final_outcome: str


class TaskExecutionService:
    """Compose task intake, isolated patching, Docker verification, and VGRO."""

    def __init__(
        self,
        task_service: TaskService,
        repository_inspector: RepositoryInspector,
        worktree_manager: WorktreeManager,
        patch_service: PatchGenerationService,
        verification_service: VerificationService,
        vgro_engine: VGRODecisionEngine,
        policy: VGROPolicy,
        recovery_orchestrator: RecoveryOrchestrator,
        provider: TaskGenerationProvider | AIProvider | None,
        execution_lease_seconds: int = 30,
        max_concurrency: int = 128,
        max_per_repository: int = 32,
    ) -> None:
        self.task_service = task_service
        self.repository_inspector = repository_inspector
        self.worktree_manager = worktree_manager
        self.patch_service = patch_service
        self.verification_service = verification_service
        self.vgro_engine = vgro_engine
        self.policy = policy
        self.recovery_orchestrator = recovery_orchestrator
        self.provider = provider
        self.execution_lease_seconds = execution_lease_seconds
        self.max_concurrency = max_concurrency
        self.max_per_repository = max_per_repository
        self.worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex}"

    def execute(self, issue: IssueCreate, owner_id: str = "local") -> TaskExecutionResult:
        task = self.task_service.create_task(
            issue.title, issue.description, issue.repository_path or "", owner_id
        )
        lease = None
        if self.task_service.database is not None:
            lease = self.task_service.claim_execution(
                task.task_id,
                self.worker_id,
                self.execution_lease_seconds,
                self.max_concurrency,
                self.max_per_repository,
            )
            if lease is None:
                raise TaskExecutionError(task.task_id, "Task execution could not be claimed.")
        return self._execute_claimed(task, issue, lease, self.worker_id)

    def run_next(
        self,
        owner_id: str,
        worker_id: str,
        max_concurrency: int,
        max_per_repository: int,
        worker_capacity: int = 1,
    ) -> TaskExecutionResult | None:
        claim = self.task_service.claim_next_execution(
            owner_id,
            worker_id,
            self.execution_lease_seconds,
            max_concurrency,
            max_per_repository,
            worker_capacity,
        )
        if claim is None:
            return None
        issue = IssueCreate(
            title=claim.task.title,
            description=claim.task.description,
            repository_path=claim.task.repository_path,
        )
        return self._execute_claimed(claim.task, issue, claim.execution, worker_id)

    def _execute_claimed(
        self,
        task: EngineeringTask,
        issue: IssueCreate,
        lease: Any,
        worker_id: str,
    ) -> TaskExecutionResult:
        heartbeat_stop = threading.Event()
        heartbeat_lost = threading.Event()
        heartbeat_thread: threading.Thread | None = None
        if lease is not None:
            heartbeat_thread = threading.Thread(
                target=self._renew_lease,
                args=(
                    task.task_id,
                    lease.execution_id,
                    worker_id,
                    heartbeat_stop,
                    heartbeat_lost,
                ),
                name=f"asep-lease-{task.task_id}",
                daemon=True,
            )
            heartbeat_thread.start()

        def assert_lease() -> None:
            if lease is None:
                return
            if heartbeat_lost.is_set() or not self.task_service.owns_execution(
                task.task_id, lease.execution_id, worker_id
            ):
                raise TaskExecutionError(task.task_id, "Execution lease was lost.")

        def update_task(**updates: object) -> EngineeringTask:
            if lease is None:
                return self.task_service.update_task(task.task_id, **updates)
            return self.task_service.update_task_for_execution(
                task.task_id, lease.execution_id, worker_id, **updates
            )

        plan: dict[str, Any] = {}
        with span(
            "asep.task.execute",
            task_id=task.task_id,
            execution_id=lease.execution_id if lease else "in-memory",
        ):
            try:
                assert_lease()
                repository = self.repository_inspector.inspect(task.repository_path)
                proposal, plan = self._generate_proposal(issue, task, repository, update_task)
                assert_lease()
                worktree = self.worktree_manager.create_worktree(task.repository_path, task.task_id)
                assert_lease()
                self.task_service.store_worktree(task.task_id, worktree)
                task = update_task(
                    worktree_path=worktree.worktree_path,
                    base_commit_sha=worktree.base_commit_sha,
                    status=LifecycleStatus.WORKTREE_READY,
                    metadata={"worktree_created": True},
                )
                patch = self.patch_service.apply_proposal(
                    task,
                    task_proposal_as_patch(proposal),
                    before_apply=assert_lease,
                )
                assert_lease()
                patch = self.task_service.store_patch(task.task_id, patch)
                task = update_task(
                    status=LifecycleStatus.PATCH_GENERATED,
                )
                task = update_task(
                    status=LifecycleStatus.PATCH_APPLIED,
                    metadata={"worktree_created": True, "patch_artifact_id": patch.patch_id},
                )
                self._verify(task, patch, update_task, assert_lease)
                assert_lease()
                decision = self._persist_decision(task.task_id)
                recovery: RecoveryExecutionResult | None = None
                if decision.another_attempt_permitted:
                    recovery = self.recovery_orchestrator.execute(task.task_id)
                final_task = self.task_service.get_task(task.task_id)
                final_patch = self.task_service.get_patch(task.task_id)
                final_report = self.task_service.get_verification_report(task.task_id)
                final_decision = (
                    recovery.latest_decision if recovery and recovery.latest_decision else decision
                )
                assert_lease()
                if lease is not None and not self.task_service.finish_execution(
                    task.task_id,
                    lease.execution_id,
                    worker_id,
                    "COMPLETED" if final_task.status == LifecycleStatus.VERIFIED else "FAILED",
                ):
                    raise TaskExecutionError(task.task_id, "Execution lease was lost.")
                return TaskExecutionResult(
                    task=final_task,
                    plan=plan,
                    patch=final_patch,
                    verification=final_report,
                    decision=final_decision,
                    recovery=recovery,
                    final_outcome=self._outcome(final_task, final_report, final_decision),
                )
            except TaskExecutionError as exc:
                if lease is None or self.task_service.owns_execution(
                    task.task_id, lease.execution_id, worker_id
                ):
                    self._fail_task(task.task_id, update_task)
                if lease is not None:
                    self.task_service.finish_execution(
                        task.task_id,
                        lease.execution_id,
                        worker_id,
                        "FAILED",
                        str(exc),
                    )
                raise TaskExecutionError(task.task_id, str(exc)) from exc
            except (
                FileNotFoundError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                if lease is None or self.task_service.owns_execution(
                    task.task_id, lease.execution_id, worker_id
                ):
                    self._fail_task(task.task_id, update_task)
                if lease is not None:
                    self.task_service.finish_execution(
                        task.task_id,
                        lease.execution_id,
                        worker_id,
                        "FAILED",
                        str(exc),
                    )
                raise TaskExecutionError(task.task_id, str(exc)) from exc
            finally:
                heartbeat_stop.set()
                if heartbeat_thread is not None:
                    heartbeat_thread.join(timeout=2)

    def _renew_lease(
        self,
        task_id: str,
        execution_id: str,
        worker_id: str,
        stop: threading.Event,
        lost: threading.Event,
    ) -> None:
        interval = max(0.25, self.execution_lease_seconds / 3)
        while not stop.wait(interval):
            try:
                renewed = self.task_service.renew_execution(
                    task_id,
                    execution_id,
                    worker_id,
                    self.execution_lease_seconds,
                )
            except SQLAlchemyError:
                lost.set()
                return
            if not renewed:
                lost.set()
                return

    def _generate_proposal(
        self,
        issue: IssueCreate,
        task: EngineeringTask,
        repository: Any,
        update_task: Callable[..., EngineeringTask],
    ) -> tuple[TaskProposal, dict[str, Any]]:
        provider = self.provider
        if provider is None:
            message = "No task-generation provider is configured."
            self._store_generation_status(
                task.task_id,
                {
                    "provider_id": "unavailable",
                    "provider_version": "unavailable-v1",
                    "status": "unavailable",
                    "error_category": "provider_unavailable",
                    "safe_message": message,
                },
                update_task,
            )
            raise TaskExecutionError(task.task_id, message)

        if isinstance(provider, AIProvider):
            return self._generate_legacy_proposal(issue, task, repository, provider, update_task)

        context: TaskGenerationContext = build_task_context(
            issue,
            task.repository_path,
            repository,
            max_file_bytes=provider.max_file_context_bytes,
            max_total_bytes=provider.max_total_context_bytes,
        )
        try:
            available, _ = provider.availability()
        except (ImportError, RuntimeError, TypeError, ValueError):
            available = False
        if not available:
            result = TaskGenerationResult(
                status="unavailable",
                provider_id=provider.provider_id,
                provider_version=provider.provider_version,
                duration_ms=0,
                error_category="provider_unavailable",
                safe_message="Configured task-generation provider is unavailable.",
            )
        else:
            try:
                result = provider.generate(context, provider.timeout_seconds)
            except (TimeoutError, RuntimeError, TypeError, ValueError):
                result = TaskGenerationResult(
                    status="failed",
                    provider_id=provider.provider_id,
                    provider_version=provider.provider_version,
                    duration_ms=0,
                    error_category="provider_error",
                    safe_message="Task-generation provider failed.",
                )

        safe_message = self._safe_generation_message(result)
        self._store_generation_status(
            task.task_id,
            {
                "provider_id": result.provider_id,
                "model_id": result.model_id,
                "provider_version": result.provider_version,
                "status": result.status,
                "duration_ms": result.duration_ms,
                "error_category": result.error_category,
                "safe_message": safe_message or None,
                "context_file_count": context.context_file_count,
                "context_bytes": context.context_bytes,
            },
            update_task,
        )
        if result.status != "proposed" or result.proposal is None:
            raise TaskExecutionError(
                task.task_id,
                safe_message or "Task-generation provider did not return a valid proposal.",
            )
        return result.proposal, generation_plan(result.proposal)

    def _generate_legacy_proposal(
        self,
        issue: IssueCreate,
        task: EngineeringTask,
        repository: Any,
        provider: AIProvider,
        update_task: Callable[..., EngineeringTask],
    ) -> tuple[TaskProposal, dict[str, Any]]:
        plan = provider.generate_plan(issue, repository)
        raw = provider.generate_patch_proposal(issue, task)
        if raw.get("status") == "rejected":
            self._store_generation_status(
                task.task_id,
                {
                    "provider_id": "legacy-adapter",
                    "provider_version": "legacy-v1",
                    "status": "rejected",
                    "error_category": "proposal_rejected",
                    "safe_message": "Task proposal was rejected by the configured provider.",
                },
                update_task,
            )
            raise TaskExecutionError(
                task.task_id,
                str(raw.get("reason", "Task proposal was rejected.")),
            )
        try:
            proposal = TaskProposal.model_validate(
                {
                    "summary": raw.get("summary", ""),
                    "explanation": raw.get("explanation") or raw.get("summary", ""),
                    "changes": raw.get("changes"),
                    "test_suggestions": raw.get("test_suggestions", []),
                }
            )
        except (TypeError, ValueError):
            self._store_generation_status(
                task.task_id,
                {
                    "provider_id": "legacy-adapter",
                    "provider_version": "legacy-v1",
                    "status": "malformed",
                    "error_category": "proposal_invalid",
                    "safe_message": "Task proposal failed strict schema validation.",
                },
                update_task,
            )
            raise TaskExecutionError(
                task.task_id, "Task proposal failed strict schema validation."
            ) from None
        self._store_generation_status(
            task.task_id,
            {
                "provider_id": "legacy-adapter",
                "provider_version": "legacy-v1",
                "status": "proposed",
                "duration_ms": 0,
                "context_file_count": len(repository.tracked_files),
                "context_bytes": 0,
            },
            update_task,
        )
        return proposal, plan

    @staticmethod
    def _safe_generation_message(result: TaskGenerationResult) -> str:
        if result.status == "unavailable":
            return "Task-generation provider is unavailable."
        if result.status == "malformed":
            return "Task-generation provider returned an invalid proposal."
        if result.status == "failed":
            return "Task-generation provider failed or timed out."
        return ""

    @staticmethod
    def _store_generation_status(
        task_id: str,
        generation: dict[str, Any],
        update_task: Callable[..., EngineeringTask],
    ) -> None:
        update_task(metadata={"task_generation": generation})

    def _verify(
        self,
        task: EngineeringTask,
        patch: PatchArtifact,
        update_task: Callable[..., EngineeringTask],
        assert_lease: Callable[[], None],
    ) -> VerificationReport:
        update_task(status=LifecycleStatus.VERIFYING)
        assert_lease()
        report = self.verification_service.run_verification(
            task.task_id, task.worktree_path or "", patch
        )
        assert_lease()
        self.task_service.store_verification_report(task.task_id, report)
        update_task(status=LifecycleStatus(report.status.value))
        return report

    def _persist_decision(self, task_id: str) -> VGRODecisionResult:
        evidence = self.task_service.get_vgro_evidence(task_id, self.policy)
        retry_budget = evidence.remaining_retry_budget or 0
        repair_budget = evidence.remaining_repair_budget or 0
        decision = self.vgro_engine.evaluate(evidence, self.policy).model_copy(
            update={
                "remaining_retry_budget": retry_budget,
                "remaining_repair_budget": repair_budget,
                "evaluation_fingerprint": evaluation_fingerprint(
                    evidence, self.policy, retry_budget, repair_budget
                ),
            }
        )
        return self.task_service.store_vgro_decision(task_id, decision)

    def _fail_task(self, task_id: str, update_task: Callable[..., EngineeringTask]) -> None:
        try:
            current = self.task_service.get_task(task_id)
            if current.status not in {
                LifecycleStatus.FAILED,
                LifecycleStatus.REJECTED,
                LifecycleStatus.BLOCKED,
                LifecycleStatus.INCOMPLETE,
            }:
                update_task(status=LifecycleStatus.FAILED)
        except (KeyError, ValueError):
            return

    @staticmethod
    def _outcome(
        task: EngineeringTask,
        report: VerificationReport,
        decision: VGRODecisionResult,
    ) -> str:
        if decision.decision.value == "ACCEPT":
            return "Task completed with independently verified evidence."
        if report.status == ReportStatus.BLOCKED:
            return "Task is blocked because Docker verification did not execute."
        return f"Task finished with VGRO decision {decision.decision.value}."
