from __future__ import annotations

import json

import pytest

from app.models.task import CheckStatus, ReportStatus, VerificationReport
from app.services.docker_service import DockerExecutionResult
from app.services.optimization_service import (
    OptimizationDecision,
    OptimizationService,
)


class FakeDocker:
    def __init__(self, outputs: list[str]) -> None:
        self.outputs = iter(outputs)

    def run(self, worktree, command, timeout_seconds):
        return DockerExecutionResult(
            CheckStatus.PASS, 0, next(self.outputs), "", 1
        )


def _verified() -> VerificationReport:
    return VerificationReport(
        task_id="task-optimization",
        status=ReportStatus.VERIFIED,
        summary="All required checks passed.",
        docker_available=True,
        image_available=True,
    )


def test_accepts_faster_candidate_within_memory_limit() -> None:
    service = OptimizationService(FakeDocker([
        json.dumps({"duration_ms": 100, "memory_bytes": 1000}),
        json.dumps({"duration_ms": 80, "memory_bytes": 1000}),
    ]))

    result = service.compare("baseline", "candidate", ["python", "bench.py"], _verified())

    assert result.decision == OptimizationDecision.ACCEPT
    assert result.speedup_ratio == 1.25
    assert result.memory_ratio == 1.0


def test_rejects_candidate_that_is_slower() -> None:
    service = OptimizationService(FakeDocker([
        json.dumps({"duration_ms": 100}),
        json.dumps({"duration_ms": 120}),
    ]))

    result = service.compare("baseline", "candidate", ["python", "bench.py"], _verified())

    assert result.decision == OptimizationDecision.REJECT


def test_blocks_malformed_or_unavailable_benchmark_evidence() -> None:
    service = OptimizationService(FakeDocker(["not-json", "{}"]))

    result = service.compare("baseline", "candidate", ["python", "bench.py"], _verified())

    assert result.decision == OptimizationDecision.BLOCKED


def test_rejects_unverified_candidate_and_shell_commands() -> None:
    service = OptimizationService(FakeDocker([]))
    report = _verified().model_copy(update={"status": ReportStatus.FAILED})

    result = service.compare("baseline", "candidate", ["python", "bench.py"], report)
    assert result.decision == OptimizationDecision.REJECT

    with pytest.raises(ValueError):
        service.compare("baseline", "candidate", ["sh", "-c", "python bench.py"], _verified())
