from __future__ import annotations

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from app.db.database import DatabaseManager
from app.db.models import Base
from app.db.repositories import TaskRepository
from app.models.task import (
    CheckStatus,
    EngineeringTask,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    VerificationCheck,
    VerificationReport,
    WorktreeRecord,
)
from app.services.task_service import TaskService
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.fingerprint import evaluation_fingerprint
from app.vgro.models import (
    RecoveryAttemptRequest,
    RecoveryAttemptStatus,
    VGROAttemptType,
    VGRODecision,
    VGRODecisionResult,
    VGROEvidence,
    VGROPolicy,
    VGROReason,
    VGROReasonCode,
)


def _manager(path: Path) -> DatabaseManager:
    manager = DatabaseManager(f"sqlite:///{path}")
    manager.init_db()
    return manager


def test_postgresql_metadata_compiles_filtered_recovery_index() -> None:
    index = next(
        index
        for index in Base.metadata.tables["recovery_attempts"].indexes
        if index.name == "uq_attempt_active_task"
    )
    ddl = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "WHERE result = 'STARTED'" in ddl


def _task(service: TaskService) -> EngineeringTask:
    return service.create_task("Persist evidence", "Ensure evidence survives process restart.", "/repo")


def _patch(task_id: str, patch_id: str = "patch-1", content: str = "diff --git a/a b/a\n") -> PatchArtifact:
    return PatchArtifact(
        task_id=task_id,
        patch_id=patch_id,
        patch_sha256=hashlib.sha256(content.encode()).hexdigest(),
        patch_size=len(content.encode()),
        diff=content,
        changed_files=["a.py"],
    )


def _report(task_id: str, summary: str) -> VerificationReport:
    return VerificationReport(
        task_id=task_id,
        status=ReportStatus.INCOMPLETE,
        summary=summary,
        checks=[
            VerificationCheck(
                check_id="docker-pytest",
                check_name="pytest",
                command=["pytest", "-q"],
                status=CheckStatus.SKIPPED,
            )
        ],
    )


def _decision(task_id: str, explanation: str = "Review") -> VGRODecisionResult:
    return VGRODecisionResult(
        task_id=task_id,
        decision=VGRODecision.HUMAN_REVIEW,
        explanation=explanation,
        reason_codes=[VGROReasonCode.EVIDENCE_MISSING],
        reasons=[
            VGROReason(
                code=VGROReasonCode.EVIDENCE_MISSING,
                explanation=explanation,
                evidence_references=[f"task:{task_id}"],
            )
        ],
        evidence_references=[f"task:{task_id}"],
        policy_version="vgro-1.0",
        another_attempt_permitted=False,
        remaining_retry_budget=1,
        remaining_repair_budget=1,
        human_approval_required=True,
        evaluation_fingerprint=hashlib.sha256(explanation.encode()).hexdigest(),
    )


def _recovery_decision(
    task_id: str, attempt_type: VGROAttemptType
) -> VGRODecisionResult:
    reason_code = (
        VGROReasonCode.TRANSIENT_INFRASTRUCTURE_FAILURE
        if attempt_type == VGROAttemptType.RETRY
        else VGROReasonCode.RECOVERABLE_FAILURE
    )
    return VGRODecisionResult(
        task_id=task_id,
        decision=VGRODecision(attempt_type.value),
        explanation="A bounded recovery attempt is permitted.",
        reason_codes=[reason_code],
        reasons=[
            VGROReason(
                code=reason_code,
                explanation="Explicitly classified failure.",
                evidence_references=[f"task:{task_id}"],
            )
        ],
        evidence_references=[f"task:{task_id}"],
        policy_version="vgro-1.0",
        another_attempt_permitted=True,
        remaining_retry_budget=1,
        remaining_repair_budget=1,
        human_approval_required=False,
        evaluation_fingerprint=hashlib.sha256(
            f"{task_id}:{attempt_type.value}".encode()
        ).hexdigest(),
    )


def test_database_initialization_enables_foreign_keys_and_runs_migrations(tmp_path: Path) -> None:
    database = _manager(tmp_path / "initial.db")
    try:
        with database.transaction() as session:
            assert session.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
            versions = session.execute(
                text("SELECT version FROM schema_migrations ORDER BY version")
            ).scalars().all()
            assert versions == [1, 2, 3, 4, 5, 6, 7, 8]
            inspector_names = set(
                session.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
                .scalars()
                .all()
            )
            assert set(Base.metadata.tables).issubset(inspector_names)
            for table_name, table in Base.metadata.tables.items():
                actual_columns = {
                    row._mapping["name"]
                    for row in session.execute(text(f"PRAGMA table_info({table_name})"))
                }
                assert actual_columns == {column.name for column in table.columns}
    finally:
        database.close()


def test_upgrade_migration_preserves_existing_v1_rows(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(database_path)
    connection.executescript(
        (Path(__file__).parents[1] / "migrations" / "001_initial_schema.sql").read_text(
            encoding="utf-8"
        )
    )
    connection.execute(
        "INSERT INTO tasks(task_id,title,description,repository_path,status,created_at,metadata) "
        "VALUES(?,?,?,?,?,?,?)",
        ("task-" + "a" * 32, "legacy", "preserve this", "/repo", "CREATED", "2026-01-01", "{}"),
    )
    connection.execute(
        "INSERT INTO patches(task_id,patch_id,patch_sha256,patch_size,diff,created_at) "
        "VALUES(?,?,?,?,?,?)",
        ("task-" + "a" * 32, "legacy-patch", "a" * 64, 1, "x", "2026-01-01"),
    )
    connection.commit()
    connection.close()

    database = _manager(database_path)
    try:
        service = TaskService(database)
        assert service.get_task("task-" + "a" * 32).description == "preserve this"
        assert service.get_patch("task-" + "a" * 32).version == 1
        with database.transaction() as session:
            columns = {
            item._mapping["name"]
            for item in session.execute(text("PRAGMA table_info(patches)"))
            }
        assert "version" in columns
    finally:
        database.close()


def test_restart_recovers_task_and_all_evidence(tmp_path: Path) -> None:
    path = tmp_path / "restart.db"
    first = _manager(path)
    service = TaskService(first)
    task = _task(service)
    worktree = WorktreeRecord(
        task_id=task.task_id,
        original_repository_path="/repo",
        worktree_path="/worktree",
        base_commit_sha="b" * 40,
    )
    service.store_worktree(task.task_id, worktree)
    service.store_patch(task.task_id, _patch(task.task_id))
    service.store_verification_report(task.task_id, _report(task.task_id, "initial report"))
    stored_decision = service.store_vgro_decision(task.task_id, _decision(task.task_id))
    first.close()

    reopened = _manager(path)
    recovered = TaskService(reopened)
    try:
        assert recovered.get_task(task.task_id) == task
        assert recovered.get_worktree(task.task_id) == worktree
        assert recovered.get_patch(task.task_id).patch_id == "patch-1"
        assert recovered.get_verification_report(task.task_id).checks[0].status == CheckStatus.SKIPPED
        assert recovered.get_latest_vgro_decision(task.task_id).decision_id == stored_decision.decision_id
    finally:
        reopened.close()


def test_patch_and_verification_histories_are_append_only(tmp_path: Path) -> None:
    database = _manager(tmp_path / "history.db")
    service = TaskService(database)
    task = _task(service)
    first_patch = _patch(task.task_id, "patch-1", "first")
    second_patch = _patch(task.task_id, "patch-2", "second")
    service.store_patch(task.task_id, first_patch)
    service.store_patch(task.task_id, second_patch)
    first_report = service.store_verification_report(task.task_id, _report(task.task_id, "first"))
    second_report = service.store_verification_report(task.task_id, _report(task.task_id, "second"))
    try:
        patches = service.list_patches(task.task_id)
        reports = service.list_verification_reports(task.task_id)
        assert [patch.version for patch in patches] == [1, 2]
        assert [patch.patch_id for patch in patches] == ["patch-1", "patch-2"]
        assert [report.sequence for report in reports] == [1, 2]
        assert [report.summary for report in reports] == ["first", "second"]
        assert reports[0].report_id != reports[1].report_id
        assert first_report.checks[0].check_id == second_report.checks[0].check_id
    finally:
        database.close()


def test_multiple_vgro_decisions_are_immutable_history(tmp_path: Path) -> None:
    database = _manager(tmp_path / "decisions.db")
    service = TaskService(database)
    task = _task(service)
    first = service.store_vgro_decision(task.task_id, _decision(task.task_id, "first"))
    second = service.store_vgro_decision(task.task_id, _decision(task.task_id, "second"))
    try:
        history = service.list_vgro_decisions(task.task_id)
        assert len(history) == 2
        assert history[0].decision_id != history[1].decision_id
        assert history[0].explanation == "first"
        assert history[1].explanation == "second"
        assert service.get_latest_vgro_decision(task.task_id).decision_id == second.decision_id
        assert first.explanation == "first"
    finally:
        database.close()


def test_recovery_attempt_atomically_consumes_persistent_budget(tmp_path: Path) -> None:
    path = tmp_path / "attempt.db"
    database = _manager(path)
    service = TaskService(database)
    task = _task(service)
    policy = VGROPolicy(max_retry_attempts=1, max_repair_attempts=2)
    request = RecoveryAttemptRequest(
        task_id=task.task_id,
        attempt_type=VGROAttemptType.RETRY,
        previous_decision=VGRODecision.RETRY,
        triggering_reason_codes=[VGROReasonCode.TRANSIENT_INFRASTRUCTURE_FAILURE],
        result=RecoveryAttemptStatus.STARTED,
    )
    service.store_vgro_decision(task.task_id, _recovery_decision(task.task_id, VGROAttemptType.RETRY))
    first = service.record_recovery_attempt(request, policy)
    assert first.attempt_number == 1
    assert (first.remaining_retry_budget, first.remaining_repair_budget) == (0, 2)
    database.close()

    reopened = _manager(path)
    recovered = TaskService(reopened)
    try:
        assert recovered.list_recovery_attempts(task.task_id)[0].attempt_id == first.attempt_id
        assert recovered.get_budget(task.task_id, policy) == (0, 2)
        with pytest.raises(ValueError, match="already authorized"):
            recovered.record_recovery_attempt(request, policy)
        assert recovered.get_budget(task.task_id, policy) == (0, 2)
        assert len(recovered.list_recovery_attempts(task.task_id)) == 1
        with pytest.raises(IntegrityError), reopened.transaction() as session:
            session.execute(
                text("UPDATE task_budgets SET retry_remaining=-1 WHERE task_id=:task"),
                {"task": task.task_id},
            )
    finally:
        reopened.close()


def test_recovery_attempt_transaction_rollback_changes_neither_table(tmp_path: Path) -> None:
    database = _manager(tmp_path / "rollback.db")
    service = TaskService(database)
    task = _task(service)
    policy = VGROPolicy(max_retry_attempts=1, max_repair_attempts=1)
    request = RecoveryAttemptRequest(
        task_id=task.task_id,
        attempt_type=VGROAttemptType.REPAIR,
        previous_decision=VGRODecision.REPAIR,
        triggering_reason_codes=[VGROReasonCode.RECOVERABLE_FAILURE],
        result=RecoveryAttemptStatus.STARTED,
    )
    service.store_vgro_decision(task.task_id, _recovery_decision(task.task_id, VGROAttemptType.REPAIR))
    with pytest.raises(RuntimeError, match="force rollback"), database.transaction() as session:
        repo = TaskRepository(session)
        repo.record_recovery_attempt(request, 1, 1)
        raise RuntimeError("force rollback")
    try:
        assert service.get_budget(task.task_id, policy) == (1, 1)
        assert service.list_recovery_attempts(task.task_id) == []
    finally:
        database.close()


def test_concurrent_recovery_requests_cannot_spend_the_same_budget(tmp_path: Path) -> None:
    database = _manager(tmp_path / "concurrent.db")
    service = TaskService(database)
    task = _task(service)
    policy = VGROPolicy(max_retry_attempts=1, max_repair_attempts=0)
    request = RecoveryAttemptRequest(
        task_id=task.task_id,
        attempt_type=VGROAttemptType.RETRY,
        previous_decision=VGRODecision.RETRY,
        triggering_reason_codes=[VGROReasonCode.TRANSIENT_INFRASTRUCTURE_FAILURE],
        result=RecoveryAttemptStatus.STARTED,
    )
    service.store_vgro_decision(task.task_id, _recovery_decision(task.task_id, VGROAttemptType.RETRY))

    def attempt() -> str:
        try:
            service.record_recovery_attempt(request, policy)
            return "created"
        except ValueError:
            return "exhausted"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: attempt(), range(2)))
        assert sorted(outcomes) == ["created", "exhausted"]
        assert service.get_budget(task.task_id, policy) == (0, 0)
        assert len(service.list_recovery_attempts(task.task_id)) == 1
    finally:
        database.close()


def test_recovery_attempt_numbers_are_unique_per_task(tmp_path: Path) -> None:
    database = _manager(tmp_path / "attempt-numbers.db")
    service = TaskService(database)
    task = _task(service)
    policy = VGROPolicy(max_retry_attempts=2, max_repair_attempts=0)
    request = RecoveryAttemptRequest(
        task_id=task.task_id,
        attempt_type=VGROAttemptType.RETRY,
        previous_decision=VGRODecision.RETRY,
        triggering_reason_codes=[VGROReasonCode.TRANSIENT_INFRASTRUCTURE_FAILURE],
        result=RecoveryAttemptStatus.STARTED,
    )
    service.store_vgro_decision(task.task_id, _recovery_decision(task.task_id, VGROAttemptType.RETRY))
    first = service.record_recovery_attempt(request, policy)
    service.complete_recovery_attempt(
        task.task_id, first.attempt_id or "", RecoveryAttemptStatus.SUCCEEDED
    )
    service.store_vgro_decision(task.task_id, _recovery_decision(task.task_id, VGROAttemptType.RETRY))
    second = service.record_recovery_attempt(request, policy)
    try:
        assert (first.attempt_number, second.attempt_number) == (1, 2)
        with pytest.raises(IntegrityError), database.transaction() as session:
            session.execute(
                text(
                    "INSERT INTO recovery_attempts "
                    "(attempt_id,task_id,attempt_number,attempt_type,previous_decision,"
                    "triggering_reason_codes,result,timestamp,remaining_retry_budget,"
                    "remaining_repair_budget) VALUES "
                    "('duplicate',:task,2,'RETRY','RETRY','[]','STARTED',CURRENT_TIMESTAMP,0,0)"
                ),
                {"task": task.task_id},
            )
    finally:
        database.close()


def test_experiment_persistence_and_lifecycle(tmp_path: Path) -> None:
    path = tmp_path / "experiments.db"
    first = _manager(path)
    service = TaskService(first)
    task = _task(service)
    experiment = service.create_experiment(task.task_id, "baseline", {"mode": "control"}, "f" * 64)
    first.close()

    reopened = _manager(path)
    recovered = TaskService(reopened)
    try:
        loaded = recovered.get_experiment(task.task_id, experiment.experiment_id)
        assert loaded.evaluation_fingerprint == "f" * 64
        assert loaded.metadata == {"mode": "control"}
        running = recovered.update_experiment(task.task_id, experiment.experiment_id, "RUNNING")
        completed = recovered.update_experiment(task.task_id, experiment.experiment_id, "COMPLETED")
        assert running.status == "RUNNING"
        assert completed.status == "COMPLETED"
        assert completed.completed_at is not None
    finally:
        reopened.close()


def test_fingerprint_is_deterministic_and_changes_for_meaningful_inputs() -> None:
    task_id = "task-" + "e" * 32
    task = EngineeringTask(
        task_id=task_id,
        title="t",
        description="d",
        repository_path="/repo",
        status=LifecycleStatus.VERIFIED,
        base_commit_sha="c" * 40,
    )
    worktree = WorktreeRecord(
        task_id=task_id,
        original_repository_path="/repo",
        worktree_path="/work",
        base_commit_sha="c" * 40,
    )
    patch = _patch(task_id)
    report = _report(task_id, "stable report")
    report.status = ReportStatus.VERIFIED
    report.docker_available = True
    report.image_available = True
    report.checks[0].status = CheckStatus.PASS
    report.checks[0].exit_code = 0
    evidence = VGROEvidence(
        task_id=task_id, task=task, worktree=worktree, patch=patch, verification=report
    )
    policy = VGROPolicy()
    same = evidence.model_copy(deep=True)
    same.verification.generated_at = datetime(2030, 1, 1, tzinfo=UTC)
    fingerprint = evaluation_fingerprint(evidence, policy, 1, 1)
    assert fingerprint == evaluation_fingerprint(same, policy, 1, 1)

    changed = evidence.model_copy(deep=True)
    changed.task.status = LifecycleStatus.FAILED
    assert fingerprint != evaluation_fingerprint(changed, policy, 1, 1)
    changed = evidence.model_copy(deep=True)
    changed.patch.diff += "# changed\n"
    assert fingerprint != evaluation_fingerprint(changed, policy, 1, 1)
    changed = evidence.model_copy(deep=True)
    changed.verification.checks[0].status = CheckStatus.FAIL
    assert fingerprint != evaluation_fingerprint(changed, policy, 1, 1)
    assert fingerprint != evaluation_fingerprint(evidence, policy, 0, 1)
    changed_policy = policy.model_copy(update={"version": "vgro-next"})
    assert fingerprint != evaluation_fingerprint(evidence, changed_policy, 1, 1)
    assert len(fingerprint) == 64


def test_engine_results_include_repeatable_fingerprints() -> None:
    task_id = "task-" + "f" * 32
    task = EngineeringTask(
        task_id=task_id,
        title="Task",
        description="Task description",
        repository_path="/repo",
        status=LifecycleStatus.CREATED,
    )
    evidence = VGROEvidence(task_id=task_id, task=task)
    engine = VGRODecisionEngine()
    policy = VGROPolicy()
    assert engine.evaluate(evidence, policy).evaluation_fingerprint == engine.evaluate(
        evidence.model_copy(deep=True), policy
    ).evaluation_fingerprint


def test_api_history_recovery_and_experiments_use_real_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import app

    database = _manager(tmp_path / "api.db")
    services = app.state.services
    persistent_service = TaskService(database)
    monkeypatch.setattr(services, "task_service", persistent_service)
    monkeypatch.setattr(
        services.recovery_orchestrator, "task_service", persistent_service
    )
    client = TestClient(app)
    task = _task(persistent_service)
    patch = _patch(task.task_id, f"patch-{task.task_id}")
    persistent_service.store_patch(task.task_id, patch)
    first_report = _report(task.task_id, "first")
    first_report.checks[0].stdout = "SENSITIVE_TEST_OUTPUT"
    persistent_service.store_verification_report(task.task_id, first_report)
    persistent_service.store_verification_report(task.task_id, _report(task.task_id, "second"))
    persistent_service.store_vgro_decision(
        task.task_id, _recovery_decision(task.task_id, VGROAttemptType.RETRY)
    )
    assert client.get(f"/api/v1/tasks/{task.task_id}/patches").json()[0]["patch_id"] == patch.patch_id
    assert len(client.get(f"/api/v1/tasks/{task.task_id}/verification-history").json()) == 2
    assert len(client.get(f"/api/v1/tasks/{task.task_id}/decisions").json()) == 1
    evidence_response = client.get(f"/api/v1/tasks/{task.task_id}/evidence")
    assert evidence_response.status_code == 200
    assert "SENSITIVE_TEST_OUTPUT" not in evidence_response.text
    assert "stdout" not in evidence_response.text

    recovery = client.post(
        f"/api/v1/tasks/{task.task_id}/recovery-attempts",
        json={
            "attempt_type": "RETRY",
            "previous_decision": "RETRY",
            "triggering_reason_codes": ["TRANSIENT_INFRASTRUCTURE_FAILURE"],
        },
    )
    assert recovery.status_code == 409
    assert client.get(f"/api/v1/tasks/{task.task_id}/recovery").json()["attempts"] == []
    first_evaluation = client.post(f"/api/v1/tasks/{task.task_id}/evaluate")
    second_evaluation = client.post(f"/api/v1/tasks/{task.task_id}/evaluate")
    assert first_evaluation.status_code == second_evaluation.status_code == 200
    assert (
        first_evaluation.json()["evaluation_fingerprint"]
        == second_evaluation.json()["evaluation_fingerprint"]
    )
    decision_history = client.get(f"/api/v1/tasks/{task.task_id}/decisions").json()
    assert len(decision_history) == 3
    assert decision_history[0]["explanation"] == "A bounded recovery attempt is permitted."
    created_experiment = client.post(
        f"/api/v1/tasks/{task.task_id}/experiments",
        json={"name": "control", "metadata": {"arm": "control"}},
    )
    assert created_experiment.status_code == 201
    experiment_id = created_experiment.json()["experiment_id"]
    assert client.get(
        f"/api/v1/tasks/{task.task_id}/experiments/{experiment_id}"
    ).status_code == 200
    assert client.post(
        f"/api/v1/tasks/{task.task_id}/experiments",
        json={"name": "unsafe", "metadata": {"access_token": "do-not-store"}},
    ).status_code == 422
    missing_task = "task-" + "0" * 32
    assert client.post(
        f"/api/v1/tasks/{missing_task}/recovery-attempts",
        json={
            "attempt_type": "RETRY",
            "previous_decision": "RETRY",
            "triggering_reason_codes": ["TRANSIENT_INFRASTRUCTURE_FAILURE"],
        },
    ).status_code == 404
    verification_history = client.get(
        f"/api/v1/tasks/{task.task_id}/verification-history"
    )
    assert verification_history.status_code == 200
    assert "stdout" not in verification_history.text
    assert "stderr" not in verification_history.text
    database.close()
