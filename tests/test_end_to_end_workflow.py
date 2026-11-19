from __future__ import annotations

from pathlib import Path

from app.repository.inspector import RepositoryInspector
from app.vgro.models import RecoveryAttemptStatus, VGROAttemptType, VGRODecision
from tests.test_recovery_orchestrator import StubRepairProvider, _fixture


def test_complete_vgro_repair_lifecycle_persists_audit_history(tmp_path: Path) -> None:
    provider = StubRepairProvider(
        {
            "status": "accepted",
            "summary": "Repair candidate",
            "changes": [
                {"path": "main.py", "action": "modify", "content": "value = 3\n"},
            ],
        }
    )
    database, service, orchestrator, task, original, _ = _fixture(
        tmp_path, VGROAttemptType.REPAIR, repair_provider=provider
    )
    try:
        inspected = RepositoryInspector(allowed_roots=[str(tmp_path)]).inspect(
            task.repository_path
        )
        assert inspected.git_initialized
        assert "main.py" in inspected.tracked_files
        result = orchestrator.execute(task.task_id, VGROAttemptType.REPAIR)
        assert result.attempts[0].result == RecoveryAttemptStatus.SUCCEEDED
        assert result.latest_decision is not None
        assert result.latest_decision.decision == VGRODecision.ACCEPT
        assert len(service.list_patches(task.task_id)) == 2
        assert len(service.list_verification_reports(task.task_id)) == 2
        assert len(service.list_vgro_decisions(task.task_id)) == 2
        assert service.list_recovery_attempts(task.task_id)[0].subsequent_decision_id
        assert service.list_patches(task.task_id)[0].patch_id == original.patch_id
    finally:
        database.close()
