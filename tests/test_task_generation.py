from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.task_generation import (
    CopilotSDKTaskGenerationProvider,
    MockTaskGenerationProvider,
    RepositoryContextBuilder,
    TaskGenerationContext,
    TaskGenerationError,
    TaskProposal,
    UnavailableTaskGenerationProvider,
    create_task_generation_provider,
)
from app.config import Settings, load_settings
from app.models.issue import IssueCreate
from app.models.task import EngineeringTask


def _proposal(path: str = "src/change.py") -> dict[str, Any]:
    return {
        "summary": "Make the requested change.",
        "explanation": "The source change addresses the stated acceptance criteria.",
        "changes": [
            {"action": "create", "path": path, "content": "VALUE = 1\n"}
        ],
        "test_suggestions": ["Run the focused regression test."],
    }


def _context(root: Path) -> tuple[IssueCreate, EngineeringTask]:
    issue = IssueCreate(title="Improve account validation", description="Reject empty account names.")
    task = EngineeringTask(
        task_id="task-" + "a" * 32,
        title=issue.title,
        description=issue.description,
        repository_path=str(root),
        worktree_path=str(root),
    )
    return issue, task


def test_unavailable_provider_is_explicit_and_never_generates() -> None:
    provider = UnavailableTaskGenerationProvider()
    assert provider.availability()["available"] is False
    with pytest.raises(TaskGenerationError, match="No task-generation provider"):
        provider.generate_proposal(
            TaskGenerationContext(
                task_id="task-" + "a" * 32,
                title="title",
                description="description",
                repository_name="repo",
                repository_structure=[],
                relevant_files={},
                metadata={},
            )
        )


def test_mock_provider_requires_explicit_task_mapping() -> None:
    context = TaskGenerationContext(
        task_id="task-" + "a" * 32,
        title="Mapped task",
        description="A test task.",
        repository_name="repo",
        repository_structure=[],
        relevant_files={},
        metadata={},
    )
    provider = MockTaskGenerationProvider({"Mapped task": _proposal()})
    assert provider.availability()["provider"] == "mock"
    assert provider.availability()["available"] is True
    assert provider.generate_proposal(context).summary == "Make the requested change."
    unmapped = MockTaskGenerationProvider()
    assert unmapped.availability()["available"] is False
    with pytest.raises(TaskGenerationError, match="no explicit proposal fixture"):
        unmapped.generate_proposal(context)


def test_provider_configuration_defaults_to_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ASEP_TASK_PROVIDER", raising=False)
    monkeypatch.delenv("ASEP_TASK_MODEL", raising=False)
    config = load_settings()
    assert config.task_provider == "unavailable"
    assert config.task_model == "auto"
    assert isinstance(
        create_task_generation_provider(
            config.task_provider, config.task_model, config.task_timeout_seconds
        ),
        UnavailableTaskGenerationProvider,
    )
    monkeypatch.setenv("ASEP_TASK_PROVIDER", "copilot-sdk")
    monkeypatch.setenv("ASEP_TASK_MODEL", "offline-test-model")
    monkeypatch.setenv("ASEP_TASK_TIMEOUT_SECONDS", "12")
    configured = load_settings()
    copilot = create_task_generation_provider(
        configured.task_provider,
        configured.task_model,
        configured.task_timeout_seconds,
    )
    assert isinstance(copilot, CopilotSDKTaskGenerationProvider)
    assert copilot.model == "offline-test-model"
    assert copilot.timeout_seconds == 12
    assert Settings(task_timeout_seconds=10).task_timeout_seconds == 10
    with pytest.raises(ValueError, match="Unsupported"):
        create_task_generation_provider("unknown", "auto", 60)


def test_context_is_bounded_filtered_sanitized_and_deterministic(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "vendor").mkdir()
    (tmp_path / "generated").mkdir()
    (tmp_path / ".env").write_text("API_KEY=private-token\n", encoding="utf-8")
    (tmp_path / "src" / "account.py").write_text(
        'def validate_account(name):\n    password = "do-not-share"\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "irrelevant.py").write_text("unrelated = True\n", encoding="utf-8")
    (tmp_path / "vendor" / "account.py").write_text("secret = 'vendor'\n", encoding="utf-8")
    (tmp_path / "generated" / "account.py").write_text("generated = True\n", encoding="utf-8")
    (tmp_path / "src" / "image.py").write_bytes(b"\x00\x01")
    (tmp_path / "src" / "large.py").write_text("x" * 100, encoding="utf-8")

    issue, task = _context(tmp_path)
    builder = RepositoryContextBuilder(max_file_bytes=80, max_total_bytes=65)
    first = builder.build(issue, task)
    second = builder.build(issue, task)

    assert first.model_dump() == second.model_dump()
    assert next(iter(first.relevant_files)) == "src/account.py"
    assert "vendor/account.py" not in first.relevant_files
    assert "generated/account.py" not in first.relevant_files
    assert "do-not-share" not in first.relevant_files["src/account.py"]
    assert "password = [REDACTED]" in first.relevant_files["src/account.py"]
    assert first.metadata["total_bytes"] <= 65
    assert first.metadata["context_sha256"] == second.metadata["context_sha256"]


def test_context_builder_rejects_worktree_root_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    issue, task = _context(linked)
    with pytest.raises(TaskGenerationError, match="not a directory"):
        RepositoryContextBuilder().build(issue, task)


@pytest.mark.parametrize(
    "proposal",
    [
        {"summary": "", "explanation": "why", "changes": [{"action": "delete", "path": "src/a.py"}]},
        {"explanation": "why", "changes": [{"action": "delete", "path": "src/a.py"}]},
        {"summary": "change", "explanation": "why", "changes": []},
        {"summary": "change", "explanation": "why", "changes": [{"action": "run", "path": "src/a.py"}]},
        {"summary": "change", "explanation": "why", "changes": [{"action": "create", "path": "../escape.py", "content": "x"}]},
        {"summary": "change", "explanation": "why", "changes": [{"action": "create", "path": "/tmp/escape.py", "content": "x"}]},
        {"summary": "change", "explanation": "why", "changes": [{"action": "create", "path": ".env", "content": "x"}]},
        {"summary": "change", "explanation": "why", "changes": [{"action": "create", "path": "vendor/x.py", "content": "x"}]},
        {"summary": "change", "explanation": "why", "changes": [{"action": "create", "path": "src/x.py"}]},
        {"summary": "change", "explanation": "why", "changes": [{"action": "rename", "path": "src/a.py", "new_path": "src/a.py"}]},
        {
            "summary": "change",
            "explanation": "why",
            "changes": [
                {"action": "create", "path": "src/a.py", "content": "one"},
                {"action": "delete", "path": "src/a.py"},
            ],
        },
    ],
)
def test_proposal_validation_rejects_invalid_shapes(proposal: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TaskProposal.model_validate(proposal)


def test_valid_proposal_has_strict_structure() -> None:
    proposal = TaskProposal.model_validate(_proposal())
    assert proposal.changes[0].action == "create"
    with pytest.raises(ValidationError):
        TaskProposal.model_validate({**_proposal(), "verified": True})


def test_copilot_sdk_provider_uses_tools_disabled_session_and_cleans_up() -> None:
    created: dict[str, Any] = {}

    class FakeSession:
        async def send_and_wait(self, prompt: str, **kwargs: Any) -> Any:
            created["prompt"] = prompt
            created["response_schema"] = kwargs["response_schema"]
            return SimpleNamespace(data=SimpleNamespace(content=json.dumps(_proposal())))

        async def disconnect(self) -> None:
            created["session_disconnected"] = True

    class FakeClient:
        async def start(self) -> None:
            created["started"] = True

        async def get_auth_status(self) -> Any:
            return SimpleNamespace(isAuthenticated=True)

        async def create_session(self, **kwargs: Any) -> FakeSession:
            created["session_options"] = kwargs
            return FakeSession()

        async def stop(self) -> None:
            created["stopped"] = True

    provider = CopilotSDKTaskGenerationProvider(
        model="auto",
        client_factory=lambda **kwargs: (created.update(client_options=kwargs) or FakeClient()),
    )
    context = TaskGenerationContext(
        task_id="task-" + "a" * 32,
        title="Task",
        description="Description",
        repository_name="repo",
        repository_structure=[],
        relevant_files={},
        metadata={},
    )

    proposal = provider.generate_proposal(context)

    assert proposal.summary == "Make the requested change."
    assert created["client_options"] == {"mode": "empty"}
    assert created["session_options"]["available_tools"] == []
    assert created["session_options"]["mcp_servers"] == {}
    assert created["session_options"]["enable_config_discovery"] is False
    assert created["response_schema"] is TaskProposal
    assert created["session_disconnected"] is True
    assert created["stopped"] is True


def test_copilot_sdk_timeout_fails_closed() -> None:
    class SlowSession:
        async def send_and_wait(self, prompt: str, **kwargs: Any) -> Any:
            await asyncio.sleep(0.1)

        async def disconnect(self) -> None:
            pass

    class FakeClient:
        async def start(self) -> None:
            pass

        async def get_auth_status(self) -> Any:
            return SimpleNamespace(isAuthenticated=True)

        async def create_session(self, **kwargs: Any) -> SlowSession:
            return SlowSession()

        async def stop(self) -> None:
            pass

    provider = CopilotSDKTaskGenerationProvider(
        timeout_seconds=0.01,
        client_factory=lambda **kwargs: FakeClient(),
    )
    context = TaskGenerationContext(
        task_id="task-" + "a" * 32,
        title="Task",
        description="Description",
        repository_name="repo",
        repository_structure=[],
        relevant_files={},
        metadata={},
    )
    with pytest.raises(TaskGenerationError) as error:
        provider.generate_proposal(context)
    assert error.value.category == "timeout"


@pytest.mark.parametrize(
    ("message", "category"),
    [
        ("not entitled to use this model", "entitlement"),
        ("authentication is required", "authentication"),
        ("rate limit 429", "rate_limited"),
    ],
)
def test_copilot_sdk_errors_are_categorized_without_exposing_details(
    message: str, category: str
) -> None:
    class FailedSession:
        async def send_and_wait(self, prompt: str, **kwargs: Any) -> Any:
            raise RuntimeError(message)

        async def disconnect(self) -> None:
            pass

    class FakeClient:
        async def start(self) -> None:
            pass

        async def get_auth_status(self) -> Any:
            return SimpleNamespace(isAuthenticated=True)

        async def create_session(self, **kwargs: Any) -> FailedSession:
            return FailedSession()

        async def stop(self) -> None:
            pass

    provider = CopilotSDKTaskGenerationProvider(
        client_factory=lambda **kwargs: FakeClient(),
    )
    context = TaskGenerationContext(
        task_id="task-" + "a" * 32,
        title="Task",
        description="Description",
        repository_name="repo",
        repository_structure=[],
        relevant_files={},
        metadata={},
    )
    with pytest.raises(TaskGenerationError) as error:
        provider.generate_proposal(context)
    assert error.value.category == category
    assert "Copilot task generation failed." == error.value.safe_message


def test_live_smoke_command_requires_explicit_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent.copilot_smoke import main

    monkeypatch.delenv("ASEP_COPILOT_SMOKE_TEST", raising=False)
    with pytest.raises(SystemExit, match="explicitly allow a live Copilot request"):
        main()
