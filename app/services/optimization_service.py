from __future__ import annotations

import json
import time
from enum import Enum
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, Field

from app.models.task import CheckStatus, ReportStatus, VerificationReport
from app.observability import span
from app.services.docker_service import DockerSandboxService


class OptimizationDecision(str, Enum):
    ACCEPT = "ACCEPT"
    REJECT = "REJECT"
    BLOCKED = "BLOCKED"


class BenchmarkMeasurement(BaseModel):
    duration_ms: float = Field(ge=0)
    memory_bytes: int | None = Field(default=None, ge=0)
    samples: int = Field(default=1, ge=1)


class OptimizationResult(BaseModel):
    decision: OptimizationDecision
    baseline: BenchmarkMeasurement | None = None
    candidate: BenchmarkMeasurement | None = None
    speedup_ratio: float | None = None
    memory_ratio: float | None = None
    explanation: str


class OptimizationService:
    """Compare verified worktree candidates using Docker-only benchmark evidence."""

    _forbidden_commands: ClassVar[set[str]] = {
        "sh", "bash", "zsh", "fish", "cmd", "powershell"
    }

    def __init__(
        self,
        docker_service: DockerSandboxService,
        *,
        minimum_speedup_ratio: float = 1.0,
        maximum_memory_ratio: float = 1.0,
    ) -> None:
        if minimum_speedup_ratio <= 0 or maximum_memory_ratio <= 0:
            raise ValueError("Optimization thresholds must be positive.")
        self.docker_service = docker_service
        self.minimum_speedup_ratio = minimum_speedup_ratio
        self.maximum_memory_ratio = maximum_memory_ratio

    def compare(
        self,
        baseline_worktree: str,
        candidate_worktree: str,
        benchmark_command: list[str],
        candidate_verification: VerificationReport,
        *,
        timeout_seconds: float = 120,
    ) -> OptimizationResult:
        self._validate_command(benchmark_command)
        if candidate_verification.status != ReportStatus.VERIFIED:
            return OptimizationResult(
                decision=OptimizationDecision.REJECT,
                explanation="Candidate optimization requires a VERIFIED report.",
            )
        with span("asep.optimization.compare", benchmark=benchmark_command[0]):
            baseline = self._run_measurement(
                baseline_worktree, benchmark_command, timeout_seconds
            )
            candidate = self._run_measurement(
                candidate_worktree, benchmark_command, timeout_seconds
            )
        if baseline is None or candidate is None:
            return OptimizationResult(
                decision=OptimizationDecision.BLOCKED,
                explanation="Benchmark evidence is unavailable or inconclusive.",
            )
        speedup = (
            baseline.duration_ms / candidate.duration_ms
            if candidate.duration_ms > 0
            else None
        )
        memory_ratio = (
            candidate.memory_bytes / baseline.memory_bytes
            if baseline.memory_bytes and candidate.memory_bytes is not None
            else None
        )
        accepted = (
            speedup is not None
            and speedup >= self.minimum_speedup_ratio
            and (
                memory_ratio is None
                or memory_ratio <= self.maximum_memory_ratio
            )
        )
        return OptimizationResult(
            decision=(
                OptimizationDecision.ACCEPT
                if accepted
                else OptimizationDecision.REJECT
            ),
            baseline=baseline,
            candidate=candidate,
            speedup_ratio=speedup,
            memory_ratio=memory_ratio,
            explanation=(
                "Candidate is faster within configured resource limits."
                if accepted
                else "Candidate did not meet configured performance or memory thresholds."
            ),
        )

    def _run_measurement(
        self, worktree: str, command: list[str], timeout_seconds: float
    ) -> BenchmarkMeasurement | None:
        started = time.monotonic()
        result = self.docker_service.run(worktree, command, timeout_seconds)
        if result.status != CheckStatus.PASS or time.monotonic() - started > timeout_seconds:
            return None
        try:
            payload = json.loads(result.stdout)
            if not isinstance(payload, dict):
                return None
            return BenchmarkMeasurement.model_validate(payload)
        except (json.JSONDecodeError, TypeError, ValueError):
            return None

    def _validate_command(self, command: list[str]) -> None:
        if not command or any(not isinstance(item, str) or not item for item in command):
            raise ValueError("Benchmark command must be a non-empty argument list.")
        if Path(command[0]).name.casefold() in self._forbidden_commands:
            raise ValueError("Shell benchmark commands are not permitted.")
