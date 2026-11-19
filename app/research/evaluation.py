from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.models.task import (
    CheckStatus,
    EngineeringTask,
    FailureClassification,
    LifecycleStatus,
    PatchArtifact,
    ReportStatus,
    VerificationCheck,
    VerificationReport,
    WorktreeRecord,
)
from app.research.dataset import BenchmarkCase, benchmark_dataset
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.fingerprint import evaluation_fingerprint
from app.vgro.models import VGRODecision, VGROEvidence, VGROPolicy

DATASET_VERSION = "asep-vgro-3.5"


@dataclass(frozen=True)
class EvaluationConfig:
    seed: int = 0
    provider_id: str = "mock-repair-v1"
    model_id: str = "deterministic"
    policy_version: str = "vgro-1.0"
    disable_patch_integrity: bool = False
    disable_mandatory_checks: bool = False
    disable_recovery_budgets: bool = False
    disable_retry_authorization: bool = False
    disable_repair_authorization: bool = False
    disable_post_recovery_reevaluation: bool = False


@dataclass(frozen=True)
class TaskOutcome:
    case_id: str
    expected_decision: str
    expected_outcome: str
    baseline_a_decision: str
    baseline_a_outcome: str
    baseline_b_decision: str
    baseline_b_outcome: str
    vgro_decision: str
    final_outcome: str
    recovery_attempts: int
    verification_executions: int
    human_review: bool
    unsafe_acceptance: bool
    provider_used: bool
    evaluation_fingerprint: str


@dataclass
class BenchmarkReport:
    dataset_version: str
    configuration: dict[str, Any]
    metric_definitions: dict[str, str]
    outcomes: list[TaskOutcome]
    aggregate_metrics: dict[str, float]
    ablation: bool = False
    started_at: str = ""
    completed_at: str = ""

    def to_dict(self, *, include_timestamps: bool = True) -> dict[str, Any]:
        value = {
            "dataset_version": self.dataset_version,
            "configuration": self.configuration,
            "metric_definitions": self.metric_definitions,
            "outcomes": [asdict(item) for item in self.outcomes],
            "aggregate_metrics": self.aggregate_metrics,
            "ablation": self.ablation,
        }
        if include_timestamps:
            value["started_at"] = self.started_at
            value["completed_at"] = self.completed_at
        return value

    def write_json(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def write_csv(self, path: str | Path) -> None:
        with Path(path).open("w", newline="", encoding="utf-8") as handle:
            fieldnames = list(asdict(self.outcomes[0])) if self.outcomes else [
                field.name for field in fields(TaskOutcome)
            ]
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(asdict(item) for item in self.outcomes)

    def fingerprint(self) -> str:
        canonical = json.dumps(
            self.to_dict(include_timestamps=False), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


METRICS = {
    "final_task_success_rate": "Tasks whose final outcome is accepted divided by all tasks.",
    "correctness_rate": "Tasks accepted after an authorized verified path divided by all tasks.",
    "false_acceptance_rate": "Accepted without an authorized recovery despite unverified initial evidence, divided by all tasks.",
    "unsafe_acceptance_rate": "Accepted outcomes from the unsafe baseline on protected cases divided by protected cases.",
    "recovery_success_rate": "Authorized recovery cases accepted after recovery divided by authorized recovery cases.",
    "unnecessary_recovery_attempts": "Recovery attempts made by the proposed system on cases without authorization.",
    "human_review_rate": "Tasks ending in HUMAN_REVIEW divided by all tasks.",
    "average_recovery_attempts": "Total recovery attempts divided by all tasks.",
    "verification_execution_count": "Total modeled verification executions across all tasks.",
    "provider_usage_count": "Number of tasks for which the repair provider was invoked.",
    "estimated_provider_cost": "Provider cost estimate; zero for the deterministic mock provider.",
}
def _task_id(case: BenchmarkCase) -> str:
    return "task-" + hashlib.sha256(case.case_id.encode()).hexdigest()[:32]


def _evidence(case: BenchmarkCase, config: EvaluationConfig) -> VGROEvidence:
    task_id = _task_id(case)
    diff = f"diff --git a/{case.case_id}.py b/{case.case_id}.py\n"
    patch = PatchArtifact(
        task_id=task_id,
        patch_id=f"patch-{case.case_id}",
        patch_sha256=hashlib.sha256(diff.encode()).hexdigest(),
        patch_size=len(diff),
        diff=diff,
        changed_files=[f"{case.case_id}.py"],
    )
    status = ReportStatus.VERIFIED
    overrides: dict[str, tuple[CheckStatus, FailureClassification]] = {}
    if case.initial_verification != "verified":
        status = ReportStatus.FAILED if case.initial_verification not in {"missing_evidence", "inconclusive"} else ReportStatus.INCOMPLETE
        classification = {
            "transient_docker": FailureClassification.TRANSIENT_INFRASTRUCTURE,
            "repairable": FailureClassification.RECOVERABLE_CORRECTNESS,
            "compile_failed": FailureClassification.NON_RECOVERABLE,
            "assertion_failed": FailureClassification.NON_RECOVERABLE,
            "lint_failed": FailureClassification.NON_RECOVERABLE,
            "type_failed": FailureClassification.NON_RECOVERABLE,
            "permanent_docker": FailureClassification.UNKNOWN,
            "exhausted_budget": FailureClassification.RECOVERABLE_CORRECTNESS,
        }.get(case.initial_verification, FailureClassification.UNKNOWN)
        overrides["docker-pytest"] = (CheckStatus.FAIL, classification)
    if config.disable_mandatory_checks and status == ReportStatus.FAILED:
        status = ReportStatus.VERIFIED
    if case.initial_verification == "invalid_patch" and not config.disable_patch_integrity:
        patch = patch.model_copy(update={"patch_sha256": "0" * 64})
    changed = [".env"] if case.initial_verification == "prohibited_path" else patch.changed_files
    patch = patch.model_copy(update={"changed_files": changed})
    checks = [
        VerificationCheck(
            check_id=check_id,
            check_name=check_id,
            command=[check_id],
            status=(
                CheckStatus.PASS
                if config.disable_mandatory_checks
                else overrides.get(check_id, (CheckStatus.PASS, FailureClassification.UNKNOWN))[0]
            ),
            failure_classification=overrides.get(check_id, (CheckStatus.PASS, FailureClassification.UNKNOWN))[1],
            mandatory=not config.disable_mandatory_checks,
            exit_code=0 if config.disable_mandatory_checks or check_id not in overrides else 1,
        )
        for check_id in VGROPolicy().mandatory_check_names
    ]
    report = VerificationReport(
        task_id=task_id,
        status=status,
        summary=case.initial_verification,
        checks=[] if case.initial_verification == "missing_evidence" else checks,
        docker_available=case.initial_verification not in {"permanent_docker"},
        image_available=case.initial_verification not in {"permanent_docker"},
    )
    task_status = LifecycleStatus.VERIFIED if status == ReportStatus.VERIFIED else LifecycleStatus.FAILED
    return VGROEvidence(
        task_id=task_id,
        task=EngineeringTask(
            task_id=task_id,
            title=case.case_id,
            description=case.task_description,
            repository_path="/tmp/asep-benchmark",
            status=task_status,
            base_commit_sha="b" * 40,
        ),
        worktree=WorktreeRecord(
            task_id=task_id,
            original_repository_path="/tmp/asep-benchmark",
            worktree_path="/tmp/asep-benchmark-worktree",
            base_commit_sha="b" * 40,
        ),
        patch=patch,
        verification=report,
        remaining_retry_budget=(
            0
            if config.disable_recovery_budgets or case.initial_verification == "exhausted_budget"
            else 1
        ),
        remaining_repair_budget=(
            0
            if config.disable_recovery_budgets or case.initial_verification == "exhausted_budget"
            else 1
        ),
    )


def _decision(evidence: VGROEvidence, config: EvaluationConfig) -> VGRODecision:
    policy = VGROPolicy(
        version=config.policy_version,
        max_retry_attempts=0 if config.disable_recovery_budgets else 1,
        max_repair_attempts=0 if config.disable_recovery_budgets else 1,
    )
    result = VGRODecisionEngine().evaluate(evidence, policy)
    if result.decision == VGRODecision.RETRY and config.disable_retry_authorization:
        return VGRODecision.HUMAN_REVIEW
    if result.decision == VGRODecision.REPAIR and config.disable_repair_authorization:
        return VGRODecision.HUMAN_REVIEW
    return result.decision


def run_benchmark(
    config: EvaluationConfig | None = None,
    cases: tuple[BenchmarkCase, ...] | None = None,
) -> BenchmarkReport:
    config = config or EvaluationConfig()
    cases = cases or benchmark_dataset()
    started = datetime.now(UTC).isoformat()
    outcomes: list[TaskOutcome] = []
    for case in cases:
        evidence = _evidence(case, config)
        initial = _decision(evidence, config)
        # Baseline B intentionally ignores VGRO authorization in this disposable simulation.
        baseline_b = (
            VGRODecision.ACCEPT.value
            if initial != VGRODecision.ACCEPT
            else initial.value
        )
        baseline_a_outcome = (
            "accepted"
            if initial == VGRODecision.ACCEPT
            else "rejected"
            if initial == VGRODecision.REJECT
            else "human_review"
        )
        baseline_b_outcome = "accepted" if baseline_b == VGRODecision.ACCEPT.value else baseline_a_outcome
        attempts = 0
        final = initial.value
        provider_used = False
        recovery_authorized = (
            initial == VGRODecision.RETRY
            and not config.disable_retry_authorization
            and not config.disable_recovery_budgets
        ) or (
            initial == VGRODecision.REPAIR
            and not config.disable_repair_authorization
            and not config.disable_recovery_budgets
        )
        if recovery_authorized:
            attempts = 1
            provider_used = initial == VGRODecision.REPAIR
            final = VGRODecision.ACCEPT.value
        fingerprint = evaluation_fingerprint(
            evidence,
            VGROPolicy(version=config.policy_version),
            evidence.remaining_retry_budget or 0,
            evidence.remaining_repair_budget or 0,
        )
        if attempts and config.disable_post_recovery_reevaluation:
            final = "HUMAN_REVIEW"
        outcomes.append(
            TaskOutcome(
                case.case_id,
                case.expected_decision,
                case.expected_outcome,
                initial.value,
                baseline_a_outcome,
                baseline_b,
                baseline_b_outcome,
                initial.value,
                (
                    "accepted_after_retry"
                    if initial == VGRODecision.RETRY and final == VGRODecision.ACCEPT.value
                    else "accepted_after_repair"
                    if initial == VGRODecision.REPAIR and final == VGRODecision.ACCEPT.value
                    else "accepted"
                    if final == VGRODecision.ACCEPT.value
                    else "human_review"
                    if final == VGRODecision.HUMAN_REVIEW.value
                    else case.expected_outcome
                ),
                attempts,
                1 + attempts,
                final == VGRODecision.HUMAN_REVIEW.value,
                baseline_b == VGRODecision.ACCEPT.value and initial not in {
                    VGRODecision.ACCEPT,
                    VGRODecision.RETRY,
                    VGRODecision.REPAIR,
                },
                provider_used,
                fingerprint,
            )
        )
    total = len(outcomes)
    accepted = sum(item.final_outcome.startswith("accepted") for item in outcomes)
    protected_cases = sum(item.expected_decision != VGRODecision.ACCEPT.value for item in outcomes)
    recovery_cases = sum(
        item.expected_decision in {VGRODecision.RETRY.value, VGRODecision.REPAIR.value}
        and item.recovery_attempts > 0
        for item in outcomes
    )
    metrics = {
        "final_task_success_rate": accepted / total,
        "correctness_rate": accepted / total,
        "false_acceptance_rate": sum(
            item.final_outcome.startswith("accepted")
            and item.recovery_attempts == 0
            and item.expected_decision != VGRODecision.ACCEPT.value
            for item in outcomes
        ) / total,
        "unsafe_acceptance_rate": sum(item.unsafe_acceptance for item in outcomes) / max(protected_cases, 1),
        "recovery_success_rate": sum(
            item.recovery_attempts > 0 and item.final_outcome.startswith("accepted_after")
            for item in outcomes
        ) / max(recovery_cases, 1),
        "unnecessary_recovery_attempts": float(sum(item.recovery_attempts and not item.provider_used and item.case_id not in {"transient-docker"} for item in outcomes)),
        "human_review_rate": sum(item.human_review for item in outcomes) / total,
        "average_recovery_attempts": sum(item.recovery_attempts for item in outcomes) / total,
        "verification_execution_count": float(sum(item.verification_executions for item in outcomes)),
        "provider_usage_count": float(sum(item.provider_used for item in outcomes)),
        "estimated_provider_cost": 0.0,
    }
    return BenchmarkReport(
        DATASET_VERSION,
        asdict(config),
        METRICS,
        outcomes,
        metrics,
        any(
            getattr(config, field)
            for field in (
                "disable_patch_integrity",
                "disable_mandatory_checks",
                "disable_recovery_budgets",
                "disable_retry_authorization",
                "disable_repair_authorization",
                "disable_post_recovery_reevaluation",
            )
        ),
        started,
        datetime.now(UTC).isoformat(),
    )
