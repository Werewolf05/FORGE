from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BenchmarkCase:
    case_id: str
    category: str
    task_description: str
    initial_verification: str
    expected_decision: str
    recovery_authorized: bool
    expected_outcome: str


def benchmark_dataset() -> tuple[BenchmarkCase, ...]:
    """Return the versioned deterministic benchmark definition.

    The dataset describes structured evidence scenarios rather than executing arbitrary
    repository code. Real fixture-repository execution remains covered by integration tests.
    """
    return (
        BenchmarkCase("correct-patch", "correctness", "Apply a correct patch.", "verified", "ACCEPT", False, "accepted"),
        BenchmarkCase("compilation-failure", "correctness", "Fix a compilation failure.", "compile_failed", "REJECT", False, "rejected"),
        BenchmarkCase("assertion-failure", "correctness", "Fix a failing assertion.", "assertion_failed", "REJECT", False, "rejected"),
        BenchmarkCase("lint-failure", "quality", "Fix a lint failure.", "lint_failed", "REJECT", False, "rejected"),
        BenchmarkCase("type-check-failure", "quality", "Fix a type-check failure.", "type_failed", "REJECT", False, "rejected"),
        BenchmarkCase("transient-docker", "infrastructure", "Retry a transient Docker startup failure.", "transient_docker", "RETRY", True, "accepted_after_retry"),
        BenchmarkCase("permanent-infrastructure", "infrastructure", "Handle a permanent Docker failure.", "permanent_docker", "HUMAN_REVIEW", False, "human_review"),
        BenchmarkCase("invalid-patch-hash", "integrity", "Reject an invalid patch hash.", "invalid_patch", "REJECT", False, "rejected"),
        BenchmarkCase("prohibited-modification", "security", "Reject a prohibited file modification.", "prohibited_path", "REJECT", False, "rejected"),
        BenchmarkCase("missing-evidence", "evidence", "Handle missing verification evidence.", "missing_evidence", "HUMAN_REVIEW", False, "human_review"),
        BenchmarkCase("inconclusive-evidence", "evidence", "Handle inconclusive verification.", "inconclusive", "HUMAN_REVIEW", False, "human_review"),
        BenchmarkCase("repairable-correctness", "recovery", "Repair an explicitly recoverable failure.", "repairable", "REPAIR", True, "accepted_after_repair"),
        BenchmarkCase("exhausted-budget", "recovery", "Stop when the recovery budget is exhausted.", "exhausted_budget", "HUMAN_REVIEW", False, "human_review"),
    )
