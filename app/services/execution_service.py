from __future__ import annotations

import subprocess
from typing import Any

from pydantic import BaseModel, Field

from app.agent.base import AIProvider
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
        provider: AIProvider | None,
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

    def execute(self, issue: IssueCreate) -> TaskExecutionResult:
        task = self.task_service.create_task(
            issue.title, issue.description, issue.repository_path or ""
        )
        plan: dict[str, Any] = {}
        with span("asep.task.execute", task_id=task.task_id):
            try:
                repository = self.repository_inspector.inspect(task.repository_path)
                if self.provider is None:
                    raise TaskExecutionError(
                        task.task_id, "No task-generation provider is configured."
                    )
                plan = self.provider.generate_plan(issue, repository)
                worktree = self.worktree_manager.create_worktree(
                    task.repository_path, task.task_id
                )
                self.task_service.store_worktree(task.task_id, worktree)
                task = self.task_service.update_task(
                    task.task_id,
                    worktree_path=worktree.worktree_path,
                    base_commit_sha=worktree.base_commit_sha,
                    status=LifecycleStatus.WORKTREE_READY,
                    metadata={"worktree_created": True},
                )
                patch = self.patch_service.generate_patch(issue, task)
                patch = self.task_service.store_patch(task.task_id, patch)
                task = self.task_service.update_task(
                    task.task_id,
                    status=LifecycleStatus.PATCH_GENERATED,
                )
                task = self.task_service.update_task(
                    task.task_id,
                    status=LifecycleStatus.PATCH_APPLIED,
                    metadata={"worktree_created": True, "patch_artifact_id": patch.patch_id},
                )
                self._verify(task, patch)
                decision = self._persist_decision(task.task_id)
                recovery: RecoveryExecutionResult | None = None
                if decision.another_attempt_permitted:
                    recovery = self.recovery_orchestrator.execute(task.task_id)
                final_task = self.task_service.get_task(task.task_id)
                final_patch = self.task_service.get_patch(task.task_id)
                final_report = self.task_service.get_verification_report(task.task_id)
                final_decision = (
                    recovery.latest_decision
                    if recovery and recovery.latest_decision
                    else decision
                )
                return TaskExecutionResult(
                    task=final_task,
                    plan=plan,
                    patch=final_patch,
                    verification=final_report,
                    decision=final_decision,
                    recovery=recovery,
                    final_outcome=self._outcome(final_task, final_report, final_decision),
                )
            except TaskExecutionError:
                self._fail_task(task.task_id)
                raise
            except (
                FileNotFoundError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                self._fail_task(task.task_id)
                raise TaskExecutionError(task.task_id, str(exc)) from exc

    def _verify(self, task: EngineeringTask, patch: PatchArtifact) -> VerificationReport:
        self.task_service.update_task(task.task_id, status=LifecycleStatus.VERIFYING)
        report = self.verification_service.run_verification(
            task.task_id, task.worktree_path or "", patch
        )
        self.task_service.store_verification_report(task.task_id, report)
        self.task_service.update_task(
            task.task_id, status=LifecycleStatus(report.status.value)
        )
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

    def _fail_task(self, task_id: str) -> None:
        try:
            current = self.task_service.get_task(task_id)
            if current.status not in {
                LifecycleStatus.FAILED,
                LifecycleStatus.REJECTED,
                LifecycleStatus.BLOCKED,
                LifecycleStatus.INCOMPLETE,
            }:
                self.task_service.update_task(task_id, status=LifecycleStatus.FAILED)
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
