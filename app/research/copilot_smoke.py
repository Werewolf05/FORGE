"""Explicit opt-in smoke test for the configured Copilot SDK provider."""

from __future__ import annotations

from app.agent.repair import (
    RepairCheckEvidence,
    RepairContext,
    RepairTaskContext,
    RepairVerificationEvidence,
)
from app.agent.repair_providers import CopilotSDKRepairProvider
from app.models.issue import RepositoryInspectionResult
from app.models.task import (
    CheckStatus,
    FailureClassification,
    LifecycleStatus,
    ReportStatus,
)


def _context() -> RepairContext:
    check = RepairCheckEvidence(
        check_id="smoke",
        check_name="smoke",
        status=CheckStatus.FAIL,
        failure_classification=FailureClassification.RECOVERABLE_CORRECTNESS,
        exit_code=1,
    )
    return RepairContext(
        task=RepairTaskContext(
            "task-smoke", "Smoke test", "Propose a safe repair.", LifecycleStatus.FAILED, None
        ),
        repository=RepositoryInspectionResult(
            repository_name="smoke",
            display_path="smoke",
            git_initialized=True,
            status_summary="",
            tracked_files=["README.md"],
            language_summary={},
            test_files=[],
            summary="smoke",
        ),
        verification=RepairVerificationEvidence(
            "report-smoke", ReportStatus.FAILED, "smoke", (check,)
        ),
        failed_checks=(check,),
        allowed_paths=("README.md",),
    )


def main() -> None:
    result = CopilotSDKRepairProvider().propose_repair(_context(), timeout_seconds=60)
    print(result)


if __name__ == "__main__":
    main()
