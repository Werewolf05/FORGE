from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.task_generation import TaskGenerationContext, TaskGenerationProvider
from app.main import app
from app.models.task import (
    CheckStatus,
    FailureClassification,
    ReportStatus,
    VerificationCheck,
    VerificationReport,
)


@dataclass(frozen=True)
class Pilot:
    proposal: dict[str, Any]
    verification: ReportStatus
    expected_task_status: str
    expected_decision: str


@pytest.mark.parametrize(
    "pilot",
    [
        pytest.param(
            Pilot(
                proposal={
                    "summary": "Fix the calculation.",
                    "explanation": "Correct the off-by-one result.",
                    "changes": [
                        {"action": "modify", "path": "src.py", "content": "value = 2\n"}
                    ],
                },
                verification=ReportStatus.VERIFIED,
                expected_task_status="VERIFIED",
                expected_decision="ACCEPT",
            ),
            id="simple-bug-fix",
        ),
        pytest.param(
            Pilot(
                proposal={
                    "summary": "Add a small feature.",
                    "explanation": "Create a deterministic feature module.",
                    "changes": [
                        {
                            "action": "create",
                            "path": "feature.py",
                            "content": "def enabled():\n    return True\n",
                        }
                    ],
                },
                verification=ReportStatus.VERIFIED,
                expected_task_status="VERIFIED",
                expected_decision="ACCEPT",
            ),
            id="small-feature",
        ),
        pytest.param(
            Pilot(
                proposal={
                    "summary": "Correct the failing test behavior.",
                    "explanation": "Update the implementation to match the expected value.",
                    "changes": [
                        {"action": "modify", "path": "src.py", "content": "value = 2\n"}
                    ],
                },
                verification=ReportStatus.VERIFIED,
                expected_task_status="VERIFIED",
                expected_decision="ACCEPT",
            ),
            id="test-failure-correction",
        ),
        pytest.param(
            Pilot(
                proposal={
                    "summary": "Introduce an unverified regression.",
                    "explanation": "This fixture must be rejected by verification evidence.",
                    "changes": [
                        {"action": "modify", "path": "src.py", "content": "value = 0\n"}
                    ],
                },
                verification=ReportStatus.FAILED,
                expected_task_status="FAILED",
                expected_decision="REJECT",
            ),
            id="regression-prevention",
        ),
        pytest.param(
            Pilot(
                proposal={"summary": "Invalid proposal", "explanation": "No changes."},
                verification=ReportStatus.INCOMPLETE,
                expected_task_status="REJECTED",
                expected_decision="HUMAN_REVIEW",
            ),
            id="invalid-task-proposal",
        ),
    ],
)
def test_mock_repository_pilots(tmp_path: Path, monkeypatch, pilot: Pilot) -> None:
    repository = tmp_path / "pilot-repository"
    repository.mkdir()
    (repository / "src.py").write_text("value = 1\n", encoding="utf-8")
    (repository / "tests").mkdir()
    (repository / "tests" / "test_src.py").write_text(
        "from src import value\n\n\ndef test_expected_value():\n    assert value == 2\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", str(repository)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.name", "Pilot Test"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "pilot@example.com"],
        check=True,
    )
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-m", "initial pilot repository"],
        check=True,
        capture_output=True,
    )

    class PilotProvider(TaskGenerationProvider):
        identity = "mock-pilot"
        model = "deterministic"

        def availability(self) -> dict[str, str | bool]:
            return {"provider": self.identity, "model": self.model, "available": True}

        def generate_proposal(self, context: TaskGenerationContext) -> dict[str, Any]:
            return pilot.proposal

    services = app.state.services
    provider = PilotProvider()
    monkeypatch.setattr(services, "task_generation_provider", provider)
    monkeypatch.setattr(services.patch_service, "provider", provider)

    def verify(task_id: str, worktree_path: str, patch) -> VerificationReport:
        failed = pilot.verification == ReportStatus.FAILED
        checks = [
            VerificationCheck(
                check_id=check_id,
                check_name=check_id,
                command=[check_id],
                status=(
                    CheckStatus.FAIL
                    if failed and check_id == "docker-pytest"
                    else CheckStatus.PASS
                ),
                failure_classification=(
                    FailureClassification.NON_RECOVERABLE
                    if failed and check_id == "docker-pytest"
                    else FailureClassification.UNKNOWN
                ),
                exit_code=1 if failed and check_id == "docker-pytest" else 0,
            )
            for check_id in (
                "changed-paths",
                "patch-integrity",
                "docker-pytest",
                "docker-ruff",
                "docker-mypy",
            )
        ]
        return VerificationReport(
            task_id=task_id,
            status=pilot.verification,
            summary="Deterministic mock-pilot verification.",
            checks=checks,
            docker_available=True,
            image_available=True,
        )

    monkeypatch.setattr(services.verification_service, "run_verification", verify)
    response = TestClient(app).post(
        "/api/v1/tasks/execute",
        json={
            "title": f"Pilot: {pilot.proposal['summary']}",
            "description": "Implement this small, isolated pilot task and verify it.",
            "repository_path": str(repository),
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["task"]["status"] == pilot.expected_task_status
    assert result["latest_vgro_decision"]["decision"] == pilot.expected_decision
    assert (result["patch"] is not None) == (pilot.expected_task_status != "REJECTED")
    assert (repository / "src.py").read_text(encoding="utf-8") == "value = 1\n"
