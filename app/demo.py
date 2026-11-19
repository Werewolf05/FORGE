"""Reproducible, disposable end-to-end ASEP demonstration."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from app.agent.repair import RepairChange, RepairContext, RepairProposal
from app.agent.repair_providers import MockRepairProvider
from app.db.database import DatabaseManager
from app.models.task import (
    CheckStatus,
    EngineeringTask,
    FailureClassification,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    VerificationReport,
)
from app.repository.inspector import RepositoryInspector
from app.services.docker_service import DockerSandboxService
from app.services.patch_service import PatchGenerationService
from app.services.recovery_orchestrator import RecoveryOrchestrator
from app.services.task_service import TaskService
from app.services.verification_service import VerificationService
from app.services.worktree_manager import WorktreeManager
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.fingerprint import evaluation_fingerprint
from app.vgro.models import VGROAttemptType, VGRODecision, VGROPolicy


class DemoRepairProvider(MockRepairProvider):
    """Deterministic mock provider that repairs the demo fixture."""

    provider_id = "mock-demo-repair-v1"

    def propose_repair(
        self, context: RepairContext, timeout_seconds: float
    ) -> RepairProposal:
        return RepairProposal(
            status="proposed",
            provider_id=self.provider_id,
            summary="Restore the demo value to the tested value.",
            changes=(
                RepairChange(
                    path="demo_project/main.py",
                    action="modify",
                    content="value = 1\n",
                ),
            ),
        )


class DemoVerificationService(VerificationService):
    """Adds deterministic recovery classification to actual Docker evidence."""

    def run_verification(
        self,
        task_id: str,
        worktree_path: str,
        patch: PatchArtifact | None,
        timeout_seconds: float | None = None,
    ) -> VerificationReport:
        report = super().run_verification(task_id, worktree_path, patch, timeout_seconds)
        checks = [
            check.model_copy(
                update={
                    "failure_classification": FailureClassification.RECOVERABLE_CORRECTNESS
                }
            )
            if check.check_id == "docker-pytest" and check.status == CheckStatus.FAIL
            else check
            for check in report.checks
        ]
        return report.model_copy(update={"checks": checks})


def _git(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _create_repository(root: Path) -> Path:
    repository = root / "repository"
    repository.mkdir()
    (repository / "app").mkdir()
    (repository / "demo_project").mkdir()
    (repository / "tests").mkdir()
    (repository / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repository / "demo_project" / "__init__.py").write_text("", encoding="utf-8")
    (repository / "demo_project" / "main.py").write_text("value = 0\n", encoding="utf-8")
    (repository / "tests" / "test_main.py").write_text(
        "from pathlib import Path\n\n\ndef test_value() -> None:\n"
        "    assert Path('demo_project/main.py').read_text() == 'value = 1\\n'\n",
        encoding="utf-8",
    )
    (repository / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 100\n", encoding="utf-8"
    )
    _git("init", str(repository))
    _git("config", "user.name", "ASEP Demo", cwd=repository)
    _git("config", "user.email", "asep-demo@example.test", cwd=repository)
    _git("add", ".", cwd=repository)
    _git("commit", "-m", "initial demo fixture", cwd=repository)
    return repository


def _persist_decision(
    service: TaskService, task_id: str, policy: VGROPolicy
) -> VGRODecision:
    evidence = service.get_vgro_evidence(task_id, policy)
    retry_budget = evidence.remaining_retry_budget or 0
    repair_budget = evidence.remaining_repair_budget or 0
    decision = VGRODecisionEngine().evaluate(evidence, policy).model_copy(
        update={
            "remaining_retry_budget": retry_budget,
            "remaining_repair_budget": repair_budget,
            "evaluation_fingerprint": evaluation_fingerprint(
                evidence, policy, retry_budget, repair_budget
            ),
        }
    )
    service.store_vgro_decision(task_id, decision)
    return decision.decision


def _run_initial(
    service: TaskService,
    task: EngineeringTask,
    patch: PatchArtifact,
    verifier: VerificationService,
) -> VerificationReport:
    service.store_patch(task.task_id, patch)
    service.update_task(task.task_id, status=LifecycleStatus.PATCH_GENERATED)
    service.update_task(task.task_id, status=LifecycleStatus.PATCH_APPLIED)
    service.update_task(task.task_id, status=LifecycleStatus.VERIFYING)
    report = verifier.run_verification(task.task_id, task.worktree_path or "", patch)
    service.store_verification_report(task.task_id, report)
    status = {
        ReportStatus.VERIFIED: LifecycleStatus.VERIFIED,
        ReportStatus.FAILED: LifecycleStatus.FAILED,
        ReportStatus.BLOCKED: LifecycleStatus.BLOCKED,
        ReportStatus.INCOMPLETE: LifecycleStatus.INCOMPLETE,
    }[report.status]
    service.update_task(task.task_id, status=status)
    return report


def _scenario(
    root: Path,
    database: DatabaseManager,
    repository: Path,
    *,
    failing: bool,
) -> dict[str, Any]:
    policy = VGROPolicy()
    service = TaskService(database)
    worktrees = WorktreeManager(str(root / "worktrees"))
    task = service.create_task(
        "Demonstrate bounded recovery" if failing else "Demonstrate successful verification",
        "Set the demo value to one and verify it independently.",
        str(repository),
    )
    worktree = worktrees.create_worktree(str(repository), task.task_id)
    service.store_worktree(task.task_id, worktree)
    service.update_task(
        task.task_id,
        worktree_path=worktree.worktree_path,
        base_commit_sha=worktree.base_commit_sha,
        status=LifecycleStatus.WORKTREE_READY,
    )
    task = service.get_task(task.task_id)
    patch_service = PatchGenerationService(worktree_manager=worktrees)
    initial_value = "value = 2\n" if failing else "value = 1\n"
    patch = patch_service.apply_proposal(
        task,
        {
            "status": "accepted",
            "summary": "Initial demo candidate",
            "changes": [            {"path": "demo_project/main.py", "action": "modify", "content": initial_value}],
        },
    )
    docker = DockerSandboxService()
    verifier = DemoVerificationService(docker)
    report = _run_initial(service, task, patch, verifier)
    initial_decision = _persist_decision(service, task.task_id, policy)
    result: dict[str, Any] = {
        "task_id": task.task_id,
        "initial_report": report.status.value,
        "initial_checks": [
            {
                "check_id": check.check_id,
                "status": check.status.value,
                "stdout": check.stdout[-500:],
                "stderr": check.stderr[-500:],
            }
            for check in report.checks
        ],
        "initial_decision": initial_decision.value,
        "verification_reports": len(service.list_verification_reports(task.task_id)),
        "patches": len(service.list_patches(task.task_id)),
    }
    if failing and initial_decision == VGRODecision.REPAIR:
        orchestrator = RecoveryOrchestrator(
            service,
            patch_service,
            worktrees,
            verifier,
            RepositoryInspector(allowed_roots=[str(root.parent)]),
            VGRODecisionEngine(),
            policy,
            DemoRepairProvider(),
            max_attempts=2,
            wall_clock_limit_seconds=300,
        )
        recovery = orchestrator.execute(task.task_id, VGROAttemptType.REPAIR)
        result.update(
            {
                "recovery_attempts": [
                    {
                        "attempt_id": attempt.attempt_id,
                        "provider_id": attempt.provider_id,
                        "result": attempt.result.value,
                        "failure_reason": attempt.failure_reason,
                    }
                    for attempt in recovery.attempts
                ],
                "final_decision": (
                    recovery.latest_decision.decision.value
                    if recovery.latest_decision
                    else None
                ),
                "final_outcome": recovery.stop_reason,
                "final_checks": (
                    [
                        {
                            "check_id": check.check_id,
                            "status": check.status.value,
                            "stdout": check.stdout[-500:],
                            "stderr": check.stderr[-500:],
                        }
                        for check in service.get_verification_report(task.task_id).checks
                    ]
                    if recovery.latest_decision
                    else []
                ),
                "verification_reports": len(
                    service.list_verification_reports(task.task_id)
                ),
                "patches": len(service.list_patches(task.task_id)),
            }
        )
    else:
        result.update(
            {
                "recovery_attempts": [],
                "final_decision": initial_decision.value,
                "final_outcome": (
                    "Recovery was not authorized because initial evidence was blocked or incomplete."
                    if failing
                    else "Initial patch verified."
                ),
            }
        )
    return result


def run_demo() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="asep-demo-") as directory:
        root = Path(directory)
        repository = _create_repository(root)
        database = DatabaseManager(f"sqlite:///{root / 'demo.db'}")
        database.init_db()
        try:
            return {
                "docker_available": DockerSandboxService().is_available(),
                "scenario_a": _scenario(root / "scenario-a", database, repository, failing=False),
                "scenario_b": _scenario(root / "scenario-b", database, repository, failing=True),
                "persistence": "SQLite evidence and recovery history persisted during the run.",
            }
        finally:
            database.close()


def main() -> None:
    print(json.dumps(run_demo(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
