from __future__ import annotations

import re
import subprocess
import time
import uuid
from pathlib import Path, PurePosixPath

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.agent.repair import (
    RepairCheckEvidence,
    RepairContext,
    RepairProvider,
    RepairTaskContext,
    RepairVerificationEvidence,
    normalize_repair_proposal,
)
from app.models.issue import RepositoryInspectionResult
from app.models.task import (
    FailureClassification,
    LifecycleStatus,
    ReportStatus,
    VerificationReport,
)
from app.repository.inspector import RepositoryInspector
from app.services.patch_service import PatchGenerationService
from app.services.task_service import TaskService
from app.services.verification_service import VerificationService
from app.services.worktree_manager import WorktreeManager
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.fingerprint import evaluation_fingerprint
from app.vgro.models import (
    RecoveryAttempt,
    RecoveryAttemptRequest,
    RecoveryAttemptStatus,
    VGROAttemptType,
    VGRODecision,
    VGRODecisionResult,
    VGROEvidence,
    VGROPolicy,
)


class RecoveryNotAuthorized(ValueError):
    pass


class RecoveryExecutionResult(BaseModel):
    task_id: str
    correlation_id: str
    attempts: list[RecoveryAttempt]
    latest_decision: VGRODecisionResult | None
    stop_reason: str


class RecoveryOrchestrator:
    """Runs only persisted VGRO-authorized recovery inside the managed task worktree."""

    def __init__(
        self,
        task_service: TaskService,
        patch_service: PatchGenerationService,
        worktree_manager: WorktreeManager,
        verification_service: VerificationService,
        repository_inspector: RepositoryInspector,
        vgro_engine: VGRODecisionEngine,
        policy: VGROPolicy,
        repair_provider: RepairProvider | None = None,
        *,
        max_attempts: int = 2,
        wall_clock_limit_seconds: int = 300,
        max_file_context_bytes: int = 16_384,
        max_total_context_bytes: int = 65_536,
    ) -> None:
        self.task_service = task_service
        self.patch_service = patch_service
        self.worktree_manager = worktree_manager
        self.verification_service = verification_service
        self.repository_inspector = repository_inspector
        self.vgro_engine = vgro_engine
        self.policy = policy
        self.repair_provider = repair_provider
        self.max_attempts = max_attempts
        self.wall_clock_limit_seconds = wall_clock_limit_seconds
        self.max_file_context_bytes = max_file_context_bytes
        self.max_total_context_bytes = max_total_context_bytes

    def execute(
        self, task_id: str, requested_type: VGROAttemptType | None = None
    ) -> RecoveryExecutionResult:
        correlation_id = f"recovery-{uuid.uuid4().hex}"
        deadline = time.monotonic() + self.wall_clock_limit_seconds
        attempts: list[RecoveryAttempt] = []
        latest_decision: VGRODecisionResult | None = None
        stop_reason = "No further VGRO-authorized recovery action is available."

        for index in range(self.max_attempts):
            decision = self.task_service.get_latest_vgro_decision(task_id)
            latest_decision = decision
            attempt_type = self._authorized_type(decision)
            if attempt_type is None:
                if not attempts:
                    raise RecoveryNotAuthorized(
                        "The latest persisted VGRO decision does not authorize recovery."
                    )
                break
            if index == 0 and requested_type is not None and requested_type != attempt_type:
                raise RecoveryNotAuthorized(
                    "Requested recovery type does not match the latest VGRO decision."
                )
            if time.monotonic() >= deadline:
                stop_reason = "Configured recovery wall-clock limit was reached."
                break

            evidence = self.task_service.get_vgro_evidence(task_id, self.policy)
            retry_budget, repair_budget = self._budgets(evidence)
            fingerprint = evaluation_fingerprint(
                evidence, self.policy, retry_budget, repair_budget
            )
            if (
                decision.task_id != task_id
                or decision.decision_id is None
                or decision.policy_version != self.policy.version
                or decision.evaluation_fingerprint != fingerprint
                or decision.remaining_retry_budget != retry_budget
                or decision.remaining_repair_budget != repair_budget
            ):
                raise RecoveryNotAuthorized(
                    "Persisted VGRO authorization no longer matches current task evidence."
                )
            if (
                attempt_type == VGROAttemptType.RETRY and retry_budget <= 0
            ) or (
                attempt_type == VGROAttemptType.REPAIR and repair_budget <= 0
            ):
                raise RecoveryNotAuthorized("The authorized recovery budget is exhausted.")
            patch = evidence.patch
            report = evidence.verification
            task = evidence.task
            worktree = evidence.worktree
            if patch is None or report is None or task is None or worktree is None:
                raise RecoveryNotAuthorized(
                    "Recovery requires task-owned patch, verification, and worktree evidence."
                )
            try:
                task_repository = Path(task.repository_path).resolve(strict=True)
                worktree_repository = Path(
                    worktree.original_repository_path
                ).resolve(strict=True)
            except OSError as exc:
                raise RecoveryNotAuthorized(
                    "The task repository reference is unavailable."
                ) from exc
            if (
                worktree.task_id != task_id
                or task.worktree_path != worktree.worktree_path
                or task.base_commit_sha != worktree.base_commit_sha
                or task_repository != worktree_repository
            ):
                raise RecoveryNotAuthorized(
                    "Task worktree references do not match the persisted task."
                )
            try:
                self.worktree_manager.validate_worktree(worktree)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                raise RecoveryNotAuthorized(
                    "The task does not have a valid managed worktree."
                ) from exc
            self._validate_failure_classification(attempt_type, report)
            remaining = self._remaining(deadline)
            attempt = self.task_service.record_recovery_attempt(
                RecoveryAttemptRequest(
                    task_id=task_id,
                    attempt_type=attempt_type,
                    previous_decision=decision.decision,
                    triggering_reason_codes=decision.reason_codes,
                    result=RecoveryAttemptStatus.STARTED,
                    authorizing_decision_id=decision.decision_id,
                    correlation_id=correlation_id,
                    original_patch_id=patch.patch_id,
                    expected_patch_id=patch.patch_id,
                    expected_report_id=report.report_id,
                ),
                self.policy,
                self.max_attempts,
            )
            resulting_patch_id: str | None = None
            verification_report: VerificationReport | None = None
            stored_report: VerificationReport | None = None
            verification_started = False
            repair_provider = self.repair_provider
            if attempt_type == VGROAttemptType.REPAIR and repair_provider is None:
                completed = self.task_service.complete_recovery_attempt(
                    task_id,
                    attempt.attempt_id or "",
                    RecoveryAttemptStatus.BLOCKED,
                    failure_reason="No repair provider is configured.",
                )
                latest_decision = self._evaluate_and_persist(task_id)
                self.task_service.link_recovery_decision(
                    task_id, attempt.attempt_id or "", latest_decision.decision_id or ""
                )
                attempts.append(
                    completed.model_copy(
                        update={"subsequent_decision_id": latest_decision.decision_id}
                    )
                )
                stop_reason = "Repair was authorized but no repair provider is configured."
                break

            try:
                if attempt_type == VGROAttemptType.REPAIR:
                    if repair_provider is None:
                        raise RecoveryNotAuthorized(
                            "No repair provider is configured for this authorized action."
                        )
                    remaining = self._remaining(deadline)
                    provider_id = getattr(repair_provider, "provider_id", None)
                    if not isinstance(provider_id, str) or not provider_id:
                        provider_type = type(repair_provider)
                        provider_id = f"{provider_type.__module__}.{provider_type.__qualname__}"
                    self.task_service.set_recovery_provider_identity(
                        task_id, attempt.attempt_id or "", provider_id
                    )
                    failed_checks = tuple(
                        check
                        for check in report.checks
                        if check.mandatory and check.status.value == "FAIL"
                    )
                    checked_failures = tuple(
                        RepairCheckEvidence(
                            check_id=check.check_id,
                            check_name=check.check_name,
                            status=check.status,
                            failure_classification=check.failure_classification,
                            exit_code=check.exit_code,
                        )
                        for check in failed_checks
                    )
                    repository = self._safe_repair_repository(
                        self.repository_inspector.inspect(task.repository_path)
                    )
                    response = repair_provider.propose_repair(
                        RepairContext(
                            task=RepairTaskContext(
                                task_id=task.task_id,
                                title=task.title,
                                description=task.description,
                                status=task.status,
                                base_commit_sha=task.base_commit_sha,
                            ),
                            repository=repository,
                            verification=RepairVerificationEvidence(
                                report_id=report.report_id,
                                status=report.status,
                                summary="Mandatory verification checks failed.",
                                failed_checks=checked_failures,
                            ),
                            failed_checks=checked_failures,
                            allowed_paths=tuple(repository.tracked_files),
                            patch_constraints={
                                "max_file_size_bytes": PatchGenerationService.max_file_size_bytes,
                                "max_patch_size_bytes": PatchGenerationService.max_patch_size_bytes,
                            },
                            source_files=self._safe_source_context(
                                task.worktree_path or "",
                                repository.tracked_files,
                                max_file_bytes=self.max_file_context_bytes,
                                max_total_bytes=self.max_total_context_bytes,
                            ),
                        ),
                        timeout_seconds=remaining,
                    )
                    self._ensure_time(deadline)
                    proposal = normalize_repair_proposal(response)
                    if proposal.status != "proposed":
                        reason = proposal.reason or (
                            f"Repair provider returned {proposal.status}."
                        )
                        completed = self.task_service.complete_recovery_attempt(
                            task_id,
                            attempt.attempt_id or "",
                            RecoveryAttemptStatus.BLOCKED,
                            failure_reason=reason,
                        )
                        latest_decision = self._evaluate_and_persist(task_id)
                        self.task_service.link_recovery_decision(
                            task_id, attempt.attempt_id or "", latest_decision.decision_id or ""
                        )
                        attempts.append(
                            completed.model_copy(
                                update={"subsequent_decision_id": latest_decision.decision_id}
                            )
                        )
                        stop_reason = reason
                        break
                    stored_patch = self.patch_service.apply_proposal(
                        task,
                        proposal.as_patch_proposal(),
                        persist=lambda candidate: self.task_service.store_patch(
                            task_id, candidate
                        ),
                    )
                    resulting_patch_id = stored_patch.patch_id
                    self.task_service.update_task(
                        task_id, status=LifecycleStatus.PATCH_APPLIED
                    )

                self._ensure_time(deadline)
                self.task_service.update_task(task_id, status=LifecycleStatus.VERIFYING)
                latest_task = self.task_service.get_task(task_id)
                current_patch = self.task_service.get_patch(task_id)
                remaining = self._remaining(deadline)
                verification_started = True
                verification_report = self.verification_service.run_verification(
                    task_id,
                    latest_task.worktree_path or "",
                    current_patch,
                    timeout_seconds=remaining,
                )
                stored_report = self.task_service.store_verification_report(
                    task_id, verification_report
                )
                resulting_patch_id = current_patch.patch_id
                self.task_service.update_task(
                    task_id, status=self._lifecycle_status(stored_report.status)
                )
                self._ensure_time(deadline)
            except (
                KeyError,
                OSError,
                RuntimeError,
                SQLAlchemyError,
                TypeError,
                ValueError,
                TimeoutError,
                subprocess.SubprocessError,
            ) as exc:
                failure_reason = (
                    "Recovery wall-clock limit was reached."
                    if isinstance(exc, TimeoutError)
                    else f"Recovery operation failed during {attempt_type.value.lower()}."
                )
                if verification_started and stored_report is None:
                    stored_report = self.task_service.store_verification_report(
                        task_id,
                        VerificationReport(
                            task_id=task_id,
                            status=ReportStatus.INCOMPLETE,
                            summary="Recovery verification could not complete.",
                            docker_available=False,
                            image_available=False,
                        ),
                    )
                current_task = self.task_service.get_task(task_id)
                if current_task.status in {
                    LifecycleStatus.PATCH_APPLIED,
                    LifecycleStatus.VERIFYING,
                }:
                    self.task_service.update_task(
                        task_id,
                        status=(
                            LifecycleStatus.INCOMPLETE
                            if current_task.status == LifecycleStatus.VERIFYING
                            and stored_report
                            and stored_report.status == ReportStatus.INCOMPLETE
                            else LifecycleStatus.FAILED
                        ),
                    )
                completed = self.task_service.complete_recovery_attempt(
                    task_id,
                    attempt.attempt_id or "",
                    RecoveryAttemptStatus.FAILED,
                    resulting_patch_id=resulting_patch_id,
                    verification_report_id=(
                        stored_report.report_id if stored_report else None
                    ),
                    failure_reason=failure_reason,
                )
                latest_decision = self._evaluate_and_persist(task_id)
                self.task_service.link_recovery_decision(
                    task_id, attempt.attempt_id or "", latest_decision.decision_id or ""
                )
                attempts.append(
                    completed.model_copy(
                        update={"subsequent_decision_id": latest_decision.decision_id}
                    )
                )
                stop_reason = failure_reason
                break

            attempt_result = (
                RecoveryAttemptStatus.BLOCKED
                if stored_report
                and stored_report.status
                in {ReportStatus.BLOCKED, ReportStatus.INCOMPLETE}
                else RecoveryAttemptStatus.SUCCEEDED
            )
            attempt_failure_reason = (
                "Docker verification could not complete."
                if attempt_result == RecoveryAttemptStatus.BLOCKED
                else None
            )
            completed = self.task_service.complete_recovery_attempt(
                task_id,
                attempt.attempt_id or "",
                attempt_result,
                resulting_patch_id=resulting_patch_id,
                verification_report_id=stored_report.report_id if stored_report else None,
                failure_reason=attempt_failure_reason,
            )
            latest_decision = self._evaluate_and_persist(task_id)
            self.task_service.link_recovery_decision(
                task_id, attempt.attempt_id or "", latest_decision.decision_id or ""
            )
            attempts.append(
                completed.model_copy(
                    update={
                        "subsequent_decision_id": latest_decision.decision_id,
                    }
                )
            )

            if latest_decision.decision not in {VGRODecision.RETRY, VGRODecision.REPAIR}:
                stop_reason = (
                    f"Recovery stopped after VGRO reevaluation returned "
                    f"{latest_decision.decision.value}."
                )
                break
            if index + 1 >= self.max_attempts:
                stop_reason = "Configured maximum recovery-attempt count was reached."
                break

        return RecoveryExecutionResult(
            task_id=task_id,
            correlation_id=correlation_id,
            attempts=attempts,
            latest_decision=latest_decision,
            stop_reason=stop_reason,
        )

    def _evaluate_and_persist(self, task_id: str) -> VGRODecisionResult:
        evidence = self.task_service.get_vgro_evidence(task_id, self.policy)
        retry_budget, repair_budget = self._budgets(evidence)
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

    @staticmethod
    def _budgets(evidence: VGROEvidence) -> tuple[int, int]:
        if (
            evidence.remaining_retry_budget is None
            or evidence.remaining_repair_budget is None
        ):
            raise RecoveryNotAuthorized("Persistent recovery budgets are unavailable.")
        return evidence.remaining_retry_budget, evidence.remaining_repair_budget

    @staticmethod
    def _authorized_type(
        decision: VGRODecisionResult,
    ) -> VGROAttemptType | None:
        if not decision.another_attempt_permitted or decision.human_approval_required:
            return None
        if decision.decision == VGRODecision.RETRY:
            return VGROAttemptType.RETRY
        if decision.decision == VGRODecision.REPAIR:
            return VGROAttemptType.REPAIR
        return None

    @staticmethod
    def _validate_failure_classification(
        attempt_type: VGROAttemptType, report: VerificationReport
    ) -> None:
        if report.status != ReportStatus.FAILED:
            raise RecoveryNotAuthorized(
                "Only explicit mandatory verification failures may authorize recovery."
            )
        failures = [
            check
            for check in report.checks
            if check.mandatory and check.status.value == "FAIL"
        ]
        if not failures:
            raise RecoveryNotAuthorized(
                "Verification report has no explicit mandatory failure to recover."
            )
        expected = (
            FailureClassification.TRANSIENT_INFRASTRUCTURE
            if attempt_type == VGROAttemptType.RETRY
            else FailureClassification.RECOVERABLE_CORRECTNESS
        )
        if any(check.failure_classification != expected for check in failures):
            raise RecoveryNotAuthorized(
                "Verification failure classification does not authorize this action."
            )

    @staticmethod
    def _lifecycle_status(status: ReportStatus) -> LifecycleStatus:
        return {
            ReportStatus.VERIFIED: LifecycleStatus.VERIFIED,
            ReportStatus.FAILED: LifecycleStatus.FAILED,
            ReportStatus.INCOMPLETE: LifecycleStatus.INCOMPLETE,
            ReportStatus.BLOCKED: LifecycleStatus.BLOCKED,
        }[status]

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Recovery wall-clock limit was reached.")
        return remaining

    def _ensure_time(self, deadline: float) -> None:
        self._remaining(deadline)

    @staticmethod
    def _safe_repair_repository(
        repository: RepositoryInspectionResult,
    ) -> RepositoryInspectionResult:
        def safe_path(path: str) -> bool:
            return not any(
                PatchGenerationService._is_sensitive_name(part)
                for part in PurePosixPath(path).parts
            )

        tracked_files = [
            path for path in repository.tracked_files if safe_path(path)
        ]
        return repository.model_copy(
            update={
                "display_path": repository.repository_name,
                "status_summary": "",
                "tracked_files": tracked_files,
                "test_files": [
                    path for path in repository.test_files if safe_path(path)
                ],
                "metadata": {},
            },
            deep=True,
        )

    @staticmethod
    def _safe_source_context(
        worktree_path: str,
        paths: list[str],
        *,
        max_file_bytes: int,
        max_total_bytes: int,
    ) -> dict[str, str]:
        root = Path(worktree_path).resolve(strict=True)
        result: dict[str, str] = {}
        total = 0
        secret_pattern = re.compile(
            r"(?i)(api[_-]?key|token|password|secret|private[_-]?key)\s*[:=]\s*['\"]?[^'\"\s]+"
        )
        for relative in paths:
            if total >= max_total_bytes:
                break
            candidate = (root / relative).resolve(strict=False)
            if not candidate.is_relative_to(root) or not candidate.is_file() or candidate.is_symlink():
                continue
            if any(PatchGenerationService._is_sensitive_name(part) for part in PurePosixPath(relative).parts):
                continue
            try:
                raw = candidate.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            content = raw[:max_file_bytes].decode("utf-8", errors="replace")
            content = secret_pattern.sub("[REDACTED_SECRET]", content)
            remaining = max_total_bytes - total
            content = content[:remaining]
            result[relative] = content
            total += len(content.encode("utf-8"))
        return result
