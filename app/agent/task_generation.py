from __future__ import annotations

import importlib.util
import re
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.agent.repair import (
    RepairContext,
    RepairTaskContext,
    RepairVerificationEvidence,
)
from app.agent.repair_providers import CopilotSDKRepairProvider
from app.models.issue import IssueCreate, RepositoryInspectionResult
from app.models.task import LifecycleStatus, ReportStatus

TaskChangeAction = Literal["create", "modify", "delete", "rename"]
TaskGenerationStatus = Literal["proposed", "unavailable", "failed", "malformed"]

_EXCLUDED_PARTS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "vendor",
    "dist",
    "build",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "coverage",
    ".cache",
    ".next",
    "generated",
    "target",
    "site-packages",
}
_SENSITIVE_PATH_PARTS = {
    ".env",
    ".ssh",
    ".aws",
    ".azure",
    ".kube",
    ".gnupg",
    ".docker",
    ".terraform",
    "secrets",
    "credentials",
}
_TEXT_SUFFIXES = {
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".rs",
    ".java",
    ".cs",
    ".md",
    ".txt",
    ".toml",
    ".ini",
    ".cfg",
    ".yaml",
    ".yml",
    ".json",
    ".html",
    ".css",
    ".sh",
}
_SECRET_PATTERNS = (
    re.compile(
        r"""(?i)(["']?\b[A-Z0-9_]*(?:api[_-]?key|access[_-]?key|secret|token|password|passwd|credential|private[_-]?key)[A-Z0-9_]*\b["']?\s*[:=]\s*)(['"]?)[A-Za-z0-9_./+=:-]{8,}\2"""
    ),
    re.compile(
        r"(?i)\b(?:api[_-]?key|token|password|secret)\s*[:=]\s*(['\"]?)[A-Za-z0-9_./+=-]{8,}\1"
    ),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
)


def _is_sensitive_path(relative: str) -> bool:
    path = PurePosixPath(relative)
    if any(
        part.casefold() in _EXCLUDED_PARTS
        or part.casefold() in _SENSITIVE_PATH_PARTS
        or part.casefold().startswith(".env")
        for part in path.parts
    ):
        return True
    name = path.name.casefold()
    return (
        name in {".netrc", ".npmrc", ".pypirc"}
        or name.endswith((".tfstate", ".pem", ".key", ".p12", ".pfx", ".der"))
        or any(term in name for term in ("credential", "secret", "private_key", "api_key"))
    )


class TaskFileChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=512)
    action: TaskChangeAction
    content: str | None = Field(default=None, max_length=262_144)
    new_path: str | None = Field(default=None, max_length=512)

    @field_validator("path", "new_path")
    @classmethod
    def validate_relative_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or "\\" in value
            or not path.parts
            or path.as_posix() != value
            or any(part in {"", ".", ".."} for part in path.parts)
            or ":" in path.parts[0]
        ):
            raise ValueError("Proposal paths must be normalized repository-relative paths.")
        if _is_sensitive_path(value):
            raise ValueError("Proposal targets a prohibited sensitive path.")
        return value


class TaskProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    summary: str = Field(min_length=1, max_length=1000)
    explanation: str = Field(min_length=1, max_length=4000)
    changes: list[TaskFileChange] = Field(min_length=1, max_length=50)
    test_suggestions: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("changes")
    @classmethod
    def validate_changes(cls, changes: list[TaskFileChange]) -> list[TaskFileChange]:
        seen: set[str] = set()
        for change in changes:
            if change.path in seen:
                raise ValueError("Proposal contains duplicate or conflicting file operations.")
            seen.add(change.path)
            if change.action in {"create", "modify"} and change.content is None:
                raise ValueError("Create and modify operations require file content.")
            if change.action == "delete" and (
                change.content is not None or change.new_path is not None
            ):
                raise ValueError("Delete operations cannot include content or a destination.")
            if change.action == "rename":
                if change.new_path is None or change.content is not None:
                    raise ValueError("Rename operations require a destination and no content.")
                if change.new_path in seen:
                    raise ValueError("Proposal contains duplicate or conflicting file operations.")
                seen.add(change.new_path)
            elif change.new_path is not None:
                raise ValueError("Only rename operations may include a destination path.")
        return changes


@dataclass(frozen=True)
class TaskGenerationContext:
    issue: IssueCreate
    repository: RepositoryInspectionResult
    source_files: dict[str, str]
    context_file_count: int
    context_bytes: int


class TaskGenerationResult(BaseModel):
    status: TaskGenerationStatus
    provider_id: str
    model_id: str | None = None
    provider_version: str | None = None
    duration_ms: int = Field(ge=0)
    proposal: TaskProposal | None = None
    error_category: str | None = None
    safe_message: str | None = None


class TaskGenerationProvider(Protocol):
    provider_id: str
    provider_version: str
    timeout_seconds: float
    max_file_context_bytes: int
    max_total_context_bytes: int

    def availability(self) -> tuple[bool, str]: ...

    def generate(
        self, context: TaskGenerationContext, timeout_seconds: float
    ) -> TaskGenerationResult: ...


def build_task_context(
    issue: IssueCreate,
    repository_path: str,
    repository: RepositoryInspectionResult,
    *,
    max_file_bytes: int = 16_384,
    max_total_bytes: int = 65_536,
) -> TaskGenerationContext:
    root = Path(repository_path).expanduser().resolve(strict=True)
    selected: list[tuple[int, str, Path]] = []
    terms = {
        term.casefold()
        for term in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", f"{issue.title} {issue.description}")
    }

    for relative in sorted(set(repository.tracked_files)):
        posix = PurePosixPath(relative)
        if (
            posix.is_absolute()
            or any(part in {"", ".", ".."} for part in posix.parts)
            or _is_sensitive_path(relative)
        ):
            continue
        path = root.joinpath(*posix.parts)
        try:
            current = root
            has_symlink_component = False
            for part in posix.parts:
                current = current / part
                if current.is_symlink():
                    has_symlink_component = True
                    break
            if has_symlink_component:
                continue
            resolved = path.resolve(strict=True)
            resolved.relative_to(root)
            if not resolved.is_file() or resolved.suffix.lower() not in _TEXT_SUFFIXES:
                continue
            if resolved.stat().st_size > max_file_bytes:
                continue
            score = sum(1 for term in terms if term in relative.casefold())
            if relative in repository.test_files or "test" in path.name.casefold():
                score += 2
            if path.name.casefold() in {
                "pyproject.toml",
                "package.json",
                "setup.cfg",
                "requirements.txt",
                "readme.md",
                "makefile",
            }:
                score += 1
            selected.append((score, relative, resolved))
        except (OSError, ValueError):
            continue

    selected.sort(key=lambda item: (-item[0], item[1]))
    source_files: dict[str, str] = {}
    total = 0
    for _, relative, path in selected:
        remaining = max_total_bytes - total
        if remaining <= 0:
            break
        try:
            raw = path.read_bytes()
            if b"\x00" in raw:
                continue
            content = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        content = _redact_sensitive_values(content)
        encoded = content.encode("utf-8")
        bounded = encoded[: min(max_file_bytes, remaining)].decode("utf-8", errors="ignore")
        if bounded:
            source_files[relative] = bounded
            total += len(bounded.encode("utf-8"))

    safe_repository = repository.model_copy(
        update={
            "tracked_files": [
                relative
                for relative in sorted(set(repository.tracked_files))
                if not _is_sensitive_path(relative)
            ]
        }
    )
    safe_issue = issue.model_copy(
        update={
            "title": _redact_sensitive_values(issue.title),
            "description": _redact_sensitive_values(issue.description),
        }
    )
    return TaskGenerationContext(
        issue=safe_issue,
        repository=safe_repository,
        source_files=source_files,
        context_file_count=len(source_files),
        context_bytes=total,
    )


def _redact_sensitive_values(content: str) -> str:
    sanitized = content
    for pattern in _SECRET_PATTERNS:
        sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized


class UnavailableTaskGenerationProvider:
    provider_id = "unavailable"
    provider_version = "unavailable-v1"
    timeout_seconds = 0.0
    max_file_context_bytes = 16_384
    max_total_context_bytes = 65_536

    def availability(self) -> tuple[bool, str]:
        return False, "No task-generation provider is configured."

    def generate(
        self, context: TaskGenerationContext, timeout_seconds: float
    ) -> TaskGenerationResult:
        del context, timeout_seconds
        return TaskGenerationResult(
            status="unavailable",
            provider_id=self.provider_id,
            provider_version="unavailable-v1",
            duration_ms=0,
            error_category="provider_unavailable",
            safe_message="No task-generation provider is configured.",
        )


class MockTaskGenerationProvider:
    """Explicit test/demo provider; it only returns a proposal supplied by its caller."""

    provider_id = "mock-task-v1"
    provider_version = "mock-task-v1"

    def __init__(
        self,
        proposal: TaskProposal | dict[str, Any] | None = None,
        *,
        timeout_seconds: float = 120.0,
    ) -> None:
        self._proposal = proposal
        self.timeout_seconds = timeout_seconds
        self.max_file_context_bytes = 16_384
        self.max_total_context_bytes = 65_536

    def availability(self) -> tuple[bool, str]:
        return (self._proposal is not None, "A deterministic proposal fixture is required.")

    def generate(
        self, context: TaskGenerationContext, timeout_seconds: float
    ) -> TaskGenerationResult:
        del context
        started = time.monotonic()
        if self._proposal is None:
            return TaskGenerationResult(
                status="unavailable",
                provider_id=self.provider_id,
                provider_version="mock-task-v1",
                duration_ms=0,
                error_category="mock_fixture_missing",
                safe_message="Mock task generation requires an explicit proposal fixture.",
            )
        try:
            proposal = TaskProposal.model_validate(self._proposal)
        except ValidationError:
            return TaskGenerationResult(
                status="malformed",
                provider_id=self.provider_id,
                provider_version="mock-task-v1",
                duration_ms=int((time.monotonic() - started) * 1000),
                error_category="proposal_invalid",
                safe_message="Mock provider proposal failed schema validation.",
            )
        if time.monotonic() - started > timeout_seconds:
            return TaskGenerationResult(
                status="failed",
                provider_id=self.provider_id,
                provider_version="mock-task-v1",
                duration_ms=int((time.monotonic() - started) * 1000),
                error_category="timeout",
                safe_message="Task proposal generation timed out.",
            )
        return TaskGenerationResult(
            status="proposed",
            provider_id=self.provider_id,
            model_id="deterministic",
            provider_version="mock-task-v1",
            duration_ms=int((time.monotonic() - started) * 1000),
            proposal=proposal,
        )


class CopilotSDKTaskGenerationProvider:
    """Task proposal adapter reusing the existing hardened Copilot SDK lifecycle."""

    provider_id = "copilot-sdk"
    provider_version = "copilot-sdk-adapter-v1"

    def __init__(
        self,
        sdk_provider: CopilotSDKRepairProvider,
        *,
        model_id: str = "auto",
        timeout_seconds: float = 120.0,
        max_file_context_bytes: int = 16_384,
        max_total_context_bytes: int = 65_536,
    ) -> None:
        self._sdk_provider = sdk_provider
        self.model_id = model_id
        self.timeout_seconds = timeout_seconds
        self.max_file_context_bytes = max_file_context_bytes
        self.max_total_context_bytes = max_total_context_bytes

    def availability(self) -> tuple[bool, str]:
        try:
            importlib.util.find_spec("copilot")
        except (ImportError, ValueError):
            return False, "The optional GitHub Copilot SDK is unavailable."
        if importlib.util.find_spec("copilot") is None:
            return False, "The optional GitHub Copilot SDK is not installed."
        return True, "Copilot SDK is installed; authentication is checked on request."

    def generate(
        self, context: TaskGenerationContext, timeout_seconds: float
    ) -> TaskGenerationResult:
        started = time.monotonic()
        repair_context = RepairContext(
            task=RepairTaskContext(
                task_id="task-proposal",
                title=_redact_sensitive_values(context.issue.title),
                description=_redact_sensitive_values(context.issue.description),
                status=LifecycleStatus.CREATED,
                base_commit_sha=None,
            ),
            repository=context.repository,
            verification=RepairVerificationEvidence(
                report_id=None,
                status=ReportStatus.INCOMPLETE,
                summary="Initial task generation; no verification has run.",
                failed_checks=(),
            ),
            failed_checks=(),
            allowed_paths=tuple(context.repository.tracked_files),
            patch_constraints={
                "max_file_bytes": 262_144,
                "max_total_bytes": 1_048_576,
            },
            source_files=context.source_files,
        )
        try:
            result = self._sdk_provider.propose_task(repair_context, timeout_seconds)
            duration_ms = int((time.monotonic() - started) * 1000)
            if result.status != "proposed":
                category = (
                    "provider_unavailable" if result.status == "unavailable" else "proposal_invalid"
                )
                return TaskGenerationResult(
                    status="unavailable" if result.status == "unavailable" else "malformed",
                    provider_id=self.provider_id,
                    model_id=result.model_id or self.model_id,
                    provider_version="copilot-sdk-adapter-v1",
                    duration_ms=duration_ms,
                    error_category=category,
                    safe_message=result.reason or "Copilot did not return a usable proposal.",
                )
            proposal = TaskProposal.model_validate(
                {
                    "summary": result.summary,
                    "explanation": result.explanation,
                    "changes": [change.as_dict() for change in result.changes],
                    "test_suggestions": list(result.test_suggestions),
                }
            )
            return TaskGenerationResult(
                status="proposed",
                provider_id=self.provider_id,
                model_id=result.model_id or self.model_id,
                provider_version="copilot-sdk-adapter-v1",
                duration_ms=duration_ms,
                proposal=proposal,
            )
        except (ValidationError, TypeError, ValueError):
            return TaskGenerationResult(
                status="malformed",
                provider_id=self.provider_id,
                model_id=self.model_id,
                provider_version="copilot-sdk-adapter-v1",
                duration_ms=int((time.monotonic() - started) * 1000),
                error_category="proposal_invalid",
                safe_message="Copilot proposal failed strict task-proposal validation.",
            )


def generation_plan(result: TaskProposal) -> dict[str, Any]:
    return {
        "provider": "task-generation",
        "summary": result.summary,
        "explanation": result.explanation,
        "proposed_files": [change.path for change in result.changes],
        "test_suggestions": result.test_suggestions,
    }


def task_proposal_as_patch(proposal: TaskProposal) -> dict[str, Any]:
    return {
        "status": "accepted",
        "summary": proposal.summary,
        "changes": [change.model_dump(exclude_none=True) for change in proposal.changes],
    }
