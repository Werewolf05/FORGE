from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.agent.base import AIProvider
from app.agent.repair import (
    RepairChange,
    RepairContext,
    RepairProposal,
)
from app.agent.repair import RepairProvider as RepairProviderProtocol
from app.agent.task_generation import MockTaskGenerationProvider, TaskGenerationProvider
from app.db.database import DatabaseManager
from app.models.issue import IssueCreate
from app.models.task import (
    CheckStatus,
    FailureClassification,
    ReportStatus,
    VerificationCheck,
    VerificationReport,
)
from app.repository.inspector import RepositoryInspector
from app.services.execution_service import TaskExecutionError, TaskExecutionService
from app.services.patch_service import PatchGenerationService
from app.services.recovery_orchestrator import RecoveryOrchestrator
from app.services.task_service import TaskService
from app.services.verification_service import VerificationService
from app.services.worktree_manager import WorktreeManager
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.models import VGRODecision, VGROPolicy


class FixtureProvider(AIProvider):
    def __init__(self, *, reject: bool = False) -> None:
        self.reject = reject

    def generate_plan(self, issue: IssueCreate, repository: object) -> dict[str, object]:
        return {"summary": f"Inspect {issue.title}", "files": ["main.py"]}

    def generate_patch_proposal(self, issue: IssueCreate, task: object) -> dict[str, object]:
        if self.reject:
            return {"status": "rejected", "reason": "invalid candidate", "changes": []}
        return {
            "status": "accepted",
            "summary": "Fix the fixture value.",
            "changes": [{"path": "main.py", "action": "modify", "content": "value = 2\n"}],
        }


class FixtureRepairProvider:
    provider_id = "mock-execution-repair-v1"

    def propose_repair(self, context: RepairContext, timeout_seconds: float) -> RepairProposal:
        return RepairProposal(
            status="proposed",
            provider_id=self.provider_id,
            summary="Restore the expected fixture value.",
            changes=(
                RepairChange(
                    path="main.py",
                    action="modify",
                    content="value = 1\n",
                ),
            ),
        )


class FixtureVerification(VerificationService):
    def __init__(self, *, fail_first: bool = False) -> None:
        self.calls = 0
        self.fail_first = fail_first

    def run_verification(self, task_id, worktree_path, patch, timeout_seconds=None):
        self.calls += 1
        failed = self.fail_first and self.calls == 1
        checks = [
            VerificationCheck(
                check_id=check_id,
                check_name=check_id,
                command=[check_id],
                status=(
                    CheckStatus.FAIL if failed and check_id == "docker-pytest" else CheckStatus.PASS
                ),
                failure_classification=(
                    FailureClassification.RECOVERABLE_CORRECTNESS
                    if failed and check_id == "docker-pytest"
                    else FailureClassification.UNKNOWN
                ),
                mandatory=True,
                exit_code=1 if failed and check_id == "docker-pytest" else 0,
            )
            for check_id in VGROPolicy().mandatory_check_names
        ]
        return VerificationReport(
            task_id=task_id,
            status=ReportStatus.FAILED if failed else ReportStatus.VERIFIED,
            summary="fixture verification",
            checks=checks,
            docker_available=True,
            image_available=True,
        )


def _repository(tmp_path: Path, *, initial_value: int = 1) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text(f"value = {initial_value}\n", encoding="utf-8")
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "ASEP"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "asep@example.test"],
        check=True,
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "fixture"], check=True, capture_output=True
    )
    return repo


def _service(
    tmp_path: Path,
    provider: AIProvider | TaskGenerationProvider | None,
    verification: VerificationService,
    repair_provider: RepairProviderProtocol | None = None,
    database: DatabaseManager | None = None,
) -> TaskExecutionService:
    task_service = TaskService(database)
    worktrees = WorktreeManager(str(tmp_path / "worktrees"))
    inspector = RepositoryInspector(allowed_roots=[str(tmp_path)])
    patch_provider = provider if isinstance(provider, AIProvider) else FixtureProvider()
    patch_service = PatchGenerationService(provider=patch_provider, worktree_manager=worktrees)
    policy = VGROPolicy()
    recovery = RecoveryOrchestrator(
        task_service,
        patch_service,
        worktrees,
        verification,
        inspector,
        VGRODecisionEngine(),
        policy,
        repair_provider,
    )
    return TaskExecutionService(
        task_service,
        inspector,
        worktrees,
        patch_service,
        verification,
        VGRODecisionEngine(),
        policy,
        recovery,
        provider,
    )


def _issue(repo: Path) -> IssueCreate:
    return IssueCreate(
        title="Fix the fixture value",
        description="Correct the value and verify the resulting change.",
        repository_path=str(repo),
    )


def _task_provider() -> MockTaskGenerationProvider:
    return MockTaskGenerationProvider(
        {
            "summary": "Correct the fixture value.",
            "explanation": "Set the fixture to the required value.",
            "changes": [{"path": "main.py", "action": "modify", "content": "value = 2\n"}],
            "test_suggestions": ["Assert the updated value."],
        }
    )


def test_successful_execution_is_isolated_and_persisted(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'evidence.db'}")
    database.init_db()
    service = _service(tmp_path, _task_provider(), FixtureVerification(), database=database)

    result = service.execute(_issue(repo))

    assert result.decision is not None
    assert result.decision.decision == VGRODecision.ACCEPT
    assert result.task.status.value == "VERIFIED"
    assert result.patch is not None
    assert result.patch.changed_files == ["main.py"]
    assert (repo / "main.py").read_text(encoding="utf-8") == "value = 1\n"
    assert result.task.worktree_path is not None
    assert Path(result.task.worktree_path, "main.py").read_text(encoding="utf-8") == "value = 2\n"

    database.close()
    reopened = DatabaseManager(f"sqlite:///{tmp_path / 'evidence.db'}")
    reopened.init_db()
    persisted = TaskService(reopened)
    assert persisted.get_task(result.task.task_id).status.value == "VERIFIED"
    generation = persisted.get_task(result.task.task_id).metadata["task_generation"]
    assert generation["provider_id"] == "mock-task-v1"
    assert generation["status"] == "proposed"
    assert generation["context_file_count"] == 1
    assert persisted.get_patch(result.task.task_id).patch_id == result.patch.patch_id
    assert persisted.get_verification_report(result.task.task_id).status == ReportStatus.VERIFIED
    executions = persisted.list_execution_attempts(result.task.task_id)
    assert len(executions) == 1
    assert executions[0].status == "COMPLETED"
    reopened.close()


def test_invalid_proposal_fails_closed(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    service = _service(tmp_path, FixtureProvider(reject=True), FixtureVerification())

    with pytest.raises(TaskExecutionError) as error:
        service.execute(_issue(repo))

    assert "invalid candidate" in str(error.value)
    assert (repo / "main.py").read_text(encoding="utf-8") == "value = 1\n"


def test_provider_unavailable_fails_closed(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'unavailable.db'}")
    database.init_db()
    service = _service(tmp_path, None, FixtureVerification(), database=database)

    with pytest.raises(TaskExecutionError) as error:
        service.execute(_issue(repo))

    assert list((tmp_path / "worktrees").glob("task-*")) == []
    task = TaskService(database).get_task(error.value.task_id)
    assert task.status.value == "FAILED"
    assert task.metadata["task_generation"]["error_category"] == "provider_unavailable"
    database.close()


def test_verification_failure_uses_authorized_bounded_recovery(tmp_path: Path) -> None:
    repo = _repository(tmp_path, initial_value=0)
    verification = FixtureVerification(fail_first=True)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'recovery.db'}")
    database.init_db()
    service = _service(
        tmp_path, _task_provider(), verification, FixtureRepairProvider(), database=database
    )

    result = service.execute(_issue(repo))

    assert result.decision is not None
    assert result.decision.decision == VGRODecision.ACCEPT
    assert result.recovery is not None
    assert len(result.recovery.attempts) == 1
    assert result.recovery.attempts[0].provider_id == "mock-execution-repair-v1"
    assert verification.calls == 2
    database.close()
