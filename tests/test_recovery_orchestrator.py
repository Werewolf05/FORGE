from __future__ import annotations

import hashlib
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.agent.repair import RepairContext
from app.db.database import DatabaseManager
from app.models.task import (
    CheckStatus,
    EngineeringTask,
    FailureClassification,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    VerificationCheck,
    VerificationReport,
)
from app.repository.git_evidence import complete_git_diff
from app.repository.inspector import RepositoryInspector
from app.services.container import AppServices
from app.services.docker_service import DockerExecutionResult
from app.services.patch_service import PatchGenerationService
from app.services.recovery_orchestrator import (
    RecoveryNotAuthorized,
    RecoveryOrchestrator,
)
from app.services.task_service import TaskService
from app.services.verification_service import VerificationService
from app.services.worktree_manager import WorktreeManager
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.fingerprint import evaluation_fingerprint
from app.vgro.models import (
    RecoveryAttemptRequest,
    RecoveryAttemptStatus,
    VGROAttemptType,
    VGRODecision,
    VGROPolicy,
    VGROReasonCode,
)


class StubDocker:
    image = "local-test-image"

    def __init__(self, *, available: bool = True, image_available: bool = True) -> None:
        self.available = available
        self.has_image = image_available
        self.commands: list[list[str]] = []

    def is_available(self, timeout_seconds: float = 10) -> bool:
        return self.available

    def image_available(self, timeout_seconds: float = 10) -> bool:
        return self.has_image

    def run(
        self, worktree_path: str, command: list[str], timeout_seconds: float = 120
    ) -> DockerExecutionResult:
        self.commands.append(command)
        return DockerExecutionResult(CheckStatus.PASS, 0, "ok", "", 1)


class TransientDocker(StubDocker):
    def run(
        self, worktree_path: str, command: list[str], timeout_seconds: float = 120
    ) -> DockerExecutionResult:
        self.commands.append(command)
        return DockerExecutionResult(
            CheckStatus.FAIL,
            125,
            "",
            "temporary Docker startup failure",
            1,
            FailureClassification.TRANSIENT_INFRASTRUCTURE,
        )


class AmbiguousFailureDocker(StubDocker):
    def run(
        self, worktree_path: str, command: list[str], timeout_seconds: float = 120
    ) -> DockerExecutionResult:
        self.commands.append(command)
        return DockerExecutionResult(
            CheckStatus.FAIL, 1, "", "connection refused in test output", 1
        )


class StubRepairProvider:
    def __init__(self, proposal: dict[str, Any]) -> None:
        self.proposal = proposal
        self.calls = 0

    def propose_repair(
        self, context: RepairContext, timeout_seconds: float
    ) -> dict[str, Any]:
        assert context.failed_checks
        assert not hasattr(context.task, "repository_path")
        assert not Path(context.repository.display_path).is_absolute()
        assert context.verification.summary == "Mandatory verification checks failed."
        assert timeout_seconds > 0
        self.calls += 1
        return self.proposal


class RaisingVerifier:
    def run_verification(
        self,
        task_id: str,
        worktree_path: str,
        patch: PatchArtifact | None,
        timeout_seconds: float | None = None,
    ) -> VerificationReport:
        raise RuntimeError("sandbox failed")


class AlwaysTransientVerifier:
    def run_verification(
        self,
        task_id: str,
        worktree_path: str,
        patch: PatchArtifact | None,
        timeout_seconds: float | None = None,
    ) -> VerificationReport:
        return _failure_report(task_id, VGROAttemptType.RETRY)


def _create_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "ASEP Test"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "asep-test@example.test"],
        check=True,
        capture_output=True,
    )
    (repo / "main.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )
    return repo


def _failure_report(task_id: str, attempt_type: VGROAttemptType) -> VerificationReport:
    failed_id = "docker-pytest"
    classification = (
        FailureClassification.TRANSIENT_INFRASTRUCTURE
        if attempt_type == VGROAttemptType.RETRY
        else FailureClassification.RECOVERABLE_CORRECTNESS
    )
    checks = [
        VerificationCheck(
            check_id=check_id,
            check_name=check_id,
            command=[check_id],
            status=CheckStatus.FAIL if check_id == failed_id else CheckStatus.PASS,
            failure_classification=classification
            if check_id == failed_id
            else FailureClassification.UNKNOWN,
            exit_code=1 if check_id == failed_id else 0,
        )
        for check_id in VGROPolicy().mandatory_check_names
    ]
    return VerificationReport(
        task_id=task_id,
        status=ReportStatus.FAILED,
        summary="One mandatory check failed.",
        checks=checks,
        docker_available=True,
        image_available=True,
    )


def _fixture(
    tmp_path: Path,
    attempt_type: VGROAttemptType = VGROAttemptType.RETRY,
    *,
    docker: StubDocker | None = None,
    repair_provider: StubRepairProvider | None = None,
    verifier: Any | None = None,
    policy: VGROPolicy | None = None,
) -> tuple[
    DatabaseManager,
    TaskService,
    RecoveryOrchestrator,
    EngineeringTask,
    PatchArtifact,
    VGROPolicy,
]:
    repo = _create_repo(tmp_path)
    manager = WorktreeManager(str(tmp_path / "worktrees"))
    database = DatabaseManager(f"sqlite:///{tmp_path / 'recovery.db'}")
    database.init_db()
    task_service = TaskService(database)
    task = task_service.create_task("Fix value", "Update the value safely.", str(repo))
    record = manager.create_worktree(str(repo), task.task_id)
    task_service.store_worktree(task.task_id, record)
    task_service.update_task(
        task.task_id,
        worktree_path=record.worktree_path,
        base_commit_sha=record.base_commit_sha,
        status=LifecycleStatus.WORKTREE_READY,
    )
    task = task_service.get_task(task.task_id)
    patch_service = PatchGenerationService(worktree_manager=manager)
    patch = patch_service.apply_proposal(
        task,
        {
            "status": "accepted",
            "summary": "Initial candidate",
            "changes": [
                {"path": "main.py", "action": "modify", "content": "value = 2\n"}
            ],
        },
    )
    stored_patch = task_service.store_patch(task.task_id, patch)
    task_service.update_task(task.task_id, status=LifecycleStatus.PATCH_GENERATED)
    task_service.update_task(task.task_id, status=LifecycleStatus.PATCH_APPLIED)
    task_service.update_task(task.task_id, status=LifecycleStatus.VERIFYING)
    task_service.update_task(task.task_id, status=LifecycleStatus.FAILED)
    task = task_service.get_task(task.task_id)
    task_service.store_verification_report(
        task.task_id, _failure_report(task.task_id, attempt_type)
    )
    policy = policy or VGROPolicy()
    evidence = task_service.get_vgro_evidence(task.task_id, policy)
    retry_budget = evidence.remaining_retry_budget or 0
    repair_budget = evidence.remaining_repair_budget or 0
    decision = VGRODecisionEngine().evaluate(evidence, policy)
    assert decision.decision == VGRODecision(attempt_type.value)
    task_service.store_vgro_decision(
        task.task_id,
        decision.model_copy(
            update={
                "remaining_retry_budget": retry_budget,
                "remaining_repair_budget": repair_budget,
                "evaluation_fingerprint": evaluation_fingerprint(
                    evidence, policy, retry_budget, repair_budget
                ),
            }
        ),
    )
    sandbox = docker or StubDocker()
    verification_service = verifier or VerificationService(sandbox)  # type: ignore[arg-type]
    orchestrator = RecoveryOrchestrator(
        task_service,
        patch_service,
        manager,
        verification_service,  # type: ignore[arg-type]
        RepositoryInspector(allowed_roots=[str(tmp_path)]),
        VGRODecisionEngine(),
        policy,
        repair_provider,
        max_attempts=2,
        wall_clock_limit_seconds=30,
    )
    return database, task_service, orchestrator, task, stored_patch, policy


def test_retry_requires_persisted_authorization_and_reverifies_in_docker(
    tmp_path: Path,
) -> None:
    database, service, orchestrator, task, _, _ = _fixture(tmp_path)
    try:
        result = orchestrator.execute(task.task_id, VGROAttemptType.RETRY)
        assert len(result.attempts) == 1
        attempt = result.attempts[0]
        assert attempt.result == RecoveryAttemptStatus.SUCCEEDED
        assert attempt.authorizing_decision_id
        assert attempt.subsequent_decision_id == result.latest_decision.decision_id
        assert attempt.verification_report_id
        assert result.latest_decision.decision == VGRODecision.ACCEPT
        assert len(service.list_verification_reports(task.task_id)) == 2
        assert service.list_recovery_attempts(task.task_id)[0].result == RecoveryAttemptStatus.SUCCEEDED
    finally:
        database.close()


def test_repair_applies_immutable_candidate_and_runs_full_verification(
    tmp_path: Path,
) -> None:
    provider = StubRepairProvider(
        {
            "status": "accepted",
            "summary": "Repair candidate",
            "changes": [
                {"path": "main.py", "action": "modify", "content": "value = 3\n"}
            ],
        }
    )
    database, service, orchestrator, task, original, _ = _fixture(
        tmp_path, VGROAttemptType.REPAIR, repair_provider=provider
    )
    try:
        result = orchestrator.execute(task.task_id, VGROAttemptType.REPAIR)
        attempt = result.attempts[0]
        patches = service.list_patches(task.task_id)
        assert provider.calls == 1
        assert attempt.provider_id == "test_recovery_orchestrator.StubRepairProvider"
        assert service.list_recovery_attempts(task.task_id)[0].provider_id == attempt.provider_id
        database.close()
        reopened = DatabaseManager(f"sqlite:///{tmp_path / 'recovery.db'}")
        reopened.init_db()
        assert TaskService(reopened).list_recovery_attempts(task.task_id)[0].provider_id == attempt.provider_id
        reopened.close()
        assert [item.patch_id for item in patches] == [
            original.patch_id,
            attempt.resulting_patch_id,
        ]
        assert patches[1].patch_sha256 == hashlib.sha256(
            patches[1].diff.encode()
        ).hexdigest()
        assert attempt.result == RecoveryAttemptStatus.SUCCEEDED
        assert attempt.verification_report_id
        assert result.latest_decision.decision == VGRODecision.ACCEPT
    finally:
        database.close()


def test_missing_repair_provider_is_recorded_blocked(tmp_path: Path) -> None:
    database, service, orchestrator, task, _, _ = _fixture(
        tmp_path, VGROAttemptType.REPAIR
    )
    try:
        result = orchestrator.execute(task.task_id, VGROAttemptType.REPAIR)
        assert result.attempts[0].result == RecoveryAttemptStatus.BLOCKED
        assert result.attempts[0].provider_id is None
        assert result.attempts[0].failure_reason == "No repair provider is configured."
        assert result.latest_decision.decision == VGRODecision.HUMAN_REVIEW
        assert service.get_budget(task.task_id, VGROPolicy()) == (1, 0)
    finally:
        database.close()


def test_docker_unavailable_blocks_retry_without_host_fallback(tmp_path: Path) -> None:
    docker = StubDocker(available=False)
    database, service, orchestrator, task, _, _ = _fixture(tmp_path, docker=docker)
    try:
        result = orchestrator.execute(task.task_id, VGROAttemptType.RETRY)
        report = service.get_verification_report(task.task_id)
        assert report.status == ReportStatus.BLOCKED
        assert docker.commands == []
        assert result.latest_decision.decision == VGRODecision.HUMAN_REVIEW
        assert result.attempts[0].result == RecoveryAttemptStatus.BLOCKED
    finally:
        database.close()


def test_transient_docker_failure_is_structured_as_retryable(tmp_path: Path) -> None:
    database, service, _, task, patch, policy = _fixture(tmp_path)
    docker = TransientDocker()
    try:
        report = VerificationService(docker).run_verification(
            task.task_id, task.worktree_path or "", patch
        )
        assert report.status == ReportStatus.FAILED
        assert docker.commands
        assert all(
            check.failure_classification == FailureClassification.TRANSIENT_INFRASTRUCTURE
            for check in report.checks
            if check.check_id.startswith("docker-")
        )
        evidence = service.get_vgro_evidence(task.task_id, policy).model_copy(
            update={"verification": report}
        )
        assert VGRODecisionEngine().evaluate(evidence, policy).decision == VGRODecision.RETRY
    finally:
        database.close()


def test_untrusted_container_output_does_not_infer_transient_failure(
    tmp_path: Path,
) -> None:
    database, service, _, task, patch, policy = _fixture(tmp_path)
    docker = AmbiguousFailureDocker()
    try:
        report = VerificationService(docker).run_verification(
            task.task_id, task.worktree_path or "", patch
        )
        assert report.status == ReportStatus.FAILED
        assert all(
            check.failure_classification == FailureClassification.UNKNOWN
            for check in report.checks
            if check.check_id.startswith("docker-")
        )
        evidence = service.get_vgro_evidence(task.task_id, policy).model_copy(
            update={"verification": report}
        )
        assert (
            VGRODecisionEngine().evaluate(evidence, policy).decision
            == VGRODecision.HUMAN_REVIEW
        )
    finally:
        database.close()


def test_permanent_failure_cannot_be_retried_and_no_decision_blocks(
    tmp_path: Path,
) -> None:
    database, service, orchestrator, task, _, _ = _fixture(tmp_path)
    try:
        report = service.get_verification_report(task.task_id)
        report.checks[2].failure_classification = FailureClassification.NON_RECOVERABLE
        report.report_id = None
        service.store_verification_report(task.task_id, report)
        evidence = service.get_vgro_evidence(task.task_id, VGROPolicy())
        decision = VGRODecisionEngine().evaluate(evidence, VGROPolicy())
        retry_budget = evidence.remaining_retry_budget or 0
        repair_budget = evidence.remaining_repair_budget or 0
        decision = decision.model_copy(
            update={
                "remaining_retry_budget": retry_budget,
                "remaining_repair_budget": repair_budget,
                "evaluation_fingerprint": evaluation_fingerprint(
                    evidence, VGROPolicy(), retry_budget, repair_budget
                ),
            }
        )
        service.store_vgro_decision(task.task_id, decision)
        assert decision.decision == VGRODecision.REJECT
        with pytest.raises(RecoveryNotAuthorized):
            orchestrator.execute(task.task_id)
        assert service.list_recovery_attempts(task.task_id) == []
        with pytest.raises(KeyError):
            orchestrator.execute("task-" + "0" * 32)
    finally:
        database.close()


def test_unmanaged_or_original_repository_path_is_never_used_for_retry(
    tmp_path: Path,
) -> None:
    database, service, orchestrator, task, _, _ = _fixture(tmp_path)
    try:
        worktree = service.get_worktree(task.task_id)
        service.store_worktree(
            task.task_id,
            worktree.model_copy(update={"worktree_path": task.repository_path}),
        )
        service.update_task(task.task_id, worktree_path=task.repository_path)
        with pytest.raises(RecoveryNotAuthorized, match="managed worktree"):
            orchestrator.execute(task.task_id, VGROAttemptType.RETRY)
        assert service.list_recovery_attempts(task.task_id) == []
    finally:
        database.close()


def test_verification_exception_is_persisted_and_restart_retains_attempt(
    tmp_path: Path,
) -> None:
    database, service, orchestrator, task, _, _ = _fixture(
        tmp_path, verifier=RaisingVerifier()
    )
    path = tmp_path / "recovery.db"
    try:
        result = orchestrator.execute(task.task_id, VGROAttemptType.RETRY)
        assert result.attempts[0].result == RecoveryAttemptStatus.FAILED
        assert result.attempts[0].failure_reason
        assert result.attempts[0].ended_at
        assert result.attempts[0].verification_report_id
        assert service.get_verification_report(task.task_id).status == ReportStatus.INCOMPLETE
        database.close()
        reopened = DatabaseManager(f"sqlite:///{path}")
        reopened.init_db()
        try:
            recovered = TaskService(reopened).list_recovery_attempts(task.task_id)
            assert recovered[0].attempt_id == result.attempts[0].attempt_id
            assert recovered[0].result == RecoveryAttemptStatus.FAILED
        finally:
            reopened.close()
    finally:
        database.close()


def test_authorized_retry_chain_reevaluates_after_each_bounded_attempt(
    tmp_path: Path,
) -> None:
    policy = VGROPolicy(max_retry_attempts=2, max_repair_attempts=0)
    database, service, orchestrator, task, _, _ = _fixture(
        tmp_path, verifier=AlwaysTransientVerifier(), policy=policy
    )
    try:
        result = orchestrator.execute(task.task_id, VGROAttemptType.RETRY)
        assert len(result.attempts) == 2
        assert all(
            attempt.result == RecoveryAttemptStatus.SUCCEEDED
            and attempt.subsequent_decision_id
            for attempt in result.attempts
        )
        assert result.attempts[0].subsequent_decision_id != result.attempts[1].subsequent_decision_id
        assert len(service.list_verification_reports(task.task_id)) == 3
        assert result.latest_decision.decision == VGRODecision.HUMAN_REVIEW
        assert service.get_budget(task.task_id, policy) == (0, 0)
    finally:
        database.close()


def test_prohibited_repair_proposal_is_rejected_and_audited(tmp_path: Path) -> None:
    provider = StubRepairProvider(
        {
            "status": "accepted",
            "changes": [
                {"path": ".env", "action": "create", "content": "secret=value\n"}
            ],
        }
    )
    database, service, orchestrator, task, _, _ = _fixture(
        tmp_path, VGROAttemptType.REPAIR, repair_provider=provider
    )
    try:
        result = orchestrator.execute(task.task_id, VGROAttemptType.REPAIR)
        assert result.attempts[0].result == RecoveryAttemptStatus.BLOCKED
        assert result.attempts[0].provider_id == "test_recovery_orchestrator.StubRepairProvider"
        assert len(service.list_patches(task.task_id)) == 1
        assert not (Path(task.worktree_path or "") / ".env").exists()
        assert result.latest_decision.decision == VGRODecision.HUMAN_REVIEW
    finally:
        database.close()


def test_candidate_patch_rolls_back_if_persistence_fails(tmp_path: Path) -> None:
    database, _, orchestrator, task, original, _ = _fixture(
        tmp_path, VGROAttemptType.REPAIR
    )

    def fail_persist(candidate: PatchArtifact) -> PatchArtifact:
        raise RuntimeError("persistence failed")

    try:
        with pytest.raises(RuntimeError, match="persistence failed"):
            orchestrator.patch_service.apply_proposal(
                task,
                {
                    "status": "accepted",
                    "changes": [
                        {
                            "path": "main.py",
                            "action": "modify",
                            "content": "value = 9\n",
                        }
                    ],
                },
                persist=fail_persist,
            )
        actual_diff = complete_git_diff(Path(task.worktree_path or ""))
        assert actual_diff.decode() == original.diff
        assert (Path(task.worktree_path or "") / "main.py").read_text(
            encoding="utf-8"
        ) == "value = 2\n"
    finally:
        database.close()


def test_interrupted_attempt_is_marked_aborted_after_recovery_timeout(
    tmp_path: Path,
) -> None:
    database, service, _, task, patch, policy = _fixture(tmp_path)
    try:
        decision = service.get_latest_vgro_decision(task.task_id)
        report = service.get_verification_report(task.task_id)
        attempt = service.record_recovery_attempt(
            RecoveryAttemptRequest(
                task_id=task.task_id,
                attempt_type=VGROAttemptType.RETRY,
                previous_decision=VGRODecision.RETRY,
                triggering_reason_codes=[VGROReasonCode.TRANSIENT_INFRASTRUCTURE_FAILURE],
                result=RecoveryAttemptStatus.STARTED,
                authorizing_decision_id=decision.decision_id,
                original_patch_id=patch.patch_id,
                expected_patch_id=patch.patch_id,
                expected_report_id=report.report_id,
            ),
            policy,
        )
        with database.transaction() as session:
            session.execute(
                text("UPDATE recovery_attempts SET started_at=:started WHERE attempt_id=:id"),
                {
                    "started": datetime.now(UTC) - timedelta(hours=1),
                    "id": attempt.attempt_id,
                },
            )
        assert service.abort_interrupted_recovery_attempts(older_than_seconds=10) == 1
        recovered = service.list_recovery_attempts(task.task_id)[0]
        assert recovered.result == RecoveryAttemptStatus.ABORTED
        assert recovered.ended_at is not None
    finally:
        database.close()


def test_recovery_api_is_task_scoped_and_rejects_missing_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, service, orchestrator, task, _, _ = _fixture(tmp_path)
    from app.main import app

    services: AppServices = app.state.services
    monkeypatch.setattr(services, "task_service", service)
    monkeypatch.setattr(services, "recovery_orchestrator", orchestrator)
    client = TestClient(app)
    try:
        missing_task = "task-" + "0" * 32
        response = client.post(
            f"/api/v1/tasks/{missing_task}/recovery/execute",
            json={"attempt_type": "RETRY"},
        )
        assert response.status_code == 404
        mismatch = client.post(
            f"/api/v1/tasks/{task.task_id}/recovery/execute",
            json={"attempt_type": "REPAIR"},
        )
        assert mismatch.status_code == 409
        success = client.post(
            f"/api/v1/tasks/{task.task_id}/recovery/execute",
            json={"attempt_type": "RETRY"},
        )
        assert success.status_code == 200
        assert success.json()["attempts"][0]["result"] == "SUCCEEDED"
        assert client.get(
            f"/api/v1/tasks/{task.task_id}/recovery"
        ).json()["attempts"][0]["authorizing_decision_id"]
        assert len(service.list_recovery_attempts(task.task_id)) == 1
    finally:
        database.close()
