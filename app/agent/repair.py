from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.models.issue import RepositoryInspectionResult
from app.models.task import (
    CheckStatus,
    FailureClassification,
    LifecycleStatus,
    ReportStatus,
)


@dataclass(frozen=True)
class RepairTaskContext:
    task_id: str
    title: str
    description: str
    status: LifecycleStatus
    base_commit_sha: str | None


@dataclass(frozen=True)
class RepairCheckEvidence:
    check_id: str
    check_name: str
    status: CheckStatus
    failure_classification: FailureClassification
    exit_code: int | None


@dataclass(frozen=True)
class RepairVerificationEvidence:
    report_id: str | None
    status: ReportStatus
    summary: str
    failed_checks: tuple[RepairCheckEvidence, ...]


@dataclass(frozen=True)
class RepairContext:
    task: RepairTaskContext
    repository: RepositoryInspectionResult
    verification: RepairVerificationEvidence
    failed_checks: tuple[RepairCheckEvidence, ...]
    allowed_paths: tuple[str, ...] = ()
    patch_constraints: dict[str, int] | None = None
    source_files: dict[str, str] | None = None


# Backward-compatible name retained for the Milestone 3.2 protocol.
RepairRequest = RepairContext


@dataclass(frozen=True)
class RepairChange:
    """Typed provider change; the patch service remains the validation boundary."""

    path: str
    action: Literal["create", "modify", "delete", "rename"]
    content: str | None = None
    new_path: str | None = None

    def as_dict(self) -> dict[str, str]:
        value: dict[str, str] = {"path": self.path, "action": self.action}
        if self.content is not None:
            value["content"] = self.content
        if self.new_path is not None:
            value["new_path"] = self.new_path
        return value


@dataclass(frozen=True)
class RepairProposal:
    """Proposal-only response returned by a repair provider."""

    status: Literal["proposed", "refused", "unavailable", "malformed"]
    provider_id: str
    summary: str = ""
    changes: tuple[RepairChange, ...] = ()
    explanation: str = ""
    test_suggestions: tuple[str, ...] = ()
    model_id: str | None = None
    metadata: dict[str, str] | None = None
    reason: str | None = None

    def as_patch_proposal(self) -> dict[str, Any]:
        return {
            "status": "accepted" if self.status == "proposed" else "rejected",
            "summary": self.summary,
            "changes": [change.as_dict() for change in self.changes],
            "reason": self.reason,
        }


class RepairProvider(Protocol):
    """Produces a structured patch proposal; it cannot apply changes or authorize recovery."""

    def propose_repair(
        self, context: RepairContext, timeout_seconds: float
    ) -> RepairProposal | dict[str, Any]: ...


def normalize_repair_proposal(
    response: RepairProposal | dict[str, Any],
) -> RepairProposal:
    """Normalize legacy providers while rejecting malformed output explicitly."""
    if isinstance(response, RepairProposal):
        if response.status == "proposed":
            if not response.summary.strip() or not response.changes:
                return RepairProposal(
                    status="malformed",
                    provider_id=response.provider_id,
                    model_id=response.model_id,
                    reason="Proposed repair must include a summary and changes.",
                )
            for change in response.changes:
                if not _valid_repair_change(change):
                    return RepairProposal(
                        status="malformed",
                        provider_id=response.provider_id,
                        model_id=response.model_id,
                        reason="Proposed repair contains an invalid change.",
                    )
        return response
    if not isinstance(response, dict):
        return RepairProposal(
            status="malformed",
            provider_id="unknown",
            reason="Provider returned a non-object response.",
        )
    raw_status = str(response.get("status", "")).lower()
    status: Literal["proposed", "refused", "unavailable", "malformed"]
    status = {
        "accepted": "proposed",
        "ready": "proposed",
        "rejected": "refused",
    }.get(raw_status, raw_status)  # type: ignore[assignment]
    if status not in {"proposed", "refused", "unavailable", "malformed"}:
        status = "malformed"
    try:
        raw_changes = response.get("changes", [])
        if not isinstance(raw_changes, list):
            raise TypeError("changes must be a list")
        changes = tuple(
            RepairChange(
                path=item["path"],
                action=item["action"],
                content=item.get("content"),
                new_path=item.get("new_path"),
            )
            for item in raw_changes
            if isinstance(item, dict)
        )
    except (KeyError, TypeError, ValueError):
        changes = ()
        status = "malformed"
    proposal = RepairProposal(
        status=status,
        provider_id=str(response.get("provider_id", response.get("provider", "unknown"))),
        summary=str(response.get("summary", "")),
        changes=changes,
        explanation=(
            response.get("explanation", "")
            if isinstance(response.get("explanation", ""), str)
            else ""
        ),
        test_suggestions=tuple(
            item
            for item in response.get("test_suggestions", [])
            if isinstance(item, str)
        )
        if isinstance(response.get("test_suggestions", []), list)
        else (),
        metadata=response.get("metadata") if isinstance(response.get("metadata"), dict) else None,
        reason=str(response["reason"]) if response.get("reason") is not None else None,
    )
    if proposal.status == "proposed" and (
        not proposal.summary.strip()
        or not proposal.changes
        or any(not _valid_repair_change(change) for change in proposal.changes)
    ):
        return proposal.__class__(
            status="malformed",
            provider_id=proposal.provider_id,
            model_id=proposal.model_id,
            reason="Proposed repair must contain a valid summary and changes.",
        )
    return proposal


def _valid_repair_change(change: RepairChange) -> bool:
    if not isinstance(change.path, str) or not change.path:
        return False
    if not isinstance(change.action, str) or change.action not in {
        "create",
        "modify",
        "delete",
        "rename",
    }:
        return False
    if change.action in {"create", "modify"} and not isinstance(change.content, str):
        return False
    return not (
        change.action == "rename"
        and (not isinstance(change.new_path, str) or not change.new_path)
    )
