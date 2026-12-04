from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.agent.repair_providers import CopilotSDKRepairProvider
from app.agent.task_generation import (
    CopilotSDKTaskGenerationProvider,
    MockTaskGenerationProvider,
    TaskGenerationContext,
    TaskProposal,
    build_task_context,
)
from app.config import Settings
from app.models.issue import IssueCreate, RepositoryInspectionResult
from app.services.container import _create_task_generation_provider


def _repository(root: Path, tracked_files: list[str]) -> RepositoryInspectionResult:
    return RepositoryInspectionResult(
        repository_name=root.name,
        display_path=root.name,
        git_initialized=True,
        status_summary="",
        tracked_files=tracked_files,
        language_summary={"python": len(tracked_files)},
        test_files=[path for path in tracked_files if "test" in path],
        summary="pilot repository",
    )


def _proposal() -> TaskProposal:
    return TaskProposal(
        summary="Fix the calculation.",
        explanation="Use the correct arithmetic operation.",
        changes=[
            {
                "path": "app.py",
                "action": "modify",
                "content": "def calculate() -> int:\n    return 2\n",
            }
        ],
    )


def test_unavailable_provider_is_default_and_fails_closed() -> None:
    assert Settings().task_provider == "unavailable"
    provider = _create_task_generation_provider(Settings())
    available, message = provider.availability()
    result = provider.generate(
        TaskGenerationContext(
            issue=IssueCreate(title="Implement", description="Implement this safely."),
            repository=_repository(Path("."), []),
            source_files={},
            context_file_count=0,
            context_bytes=0,
        ),
        1,
    )

    assert not available
    assert message
    assert result.status == "unavailable"
    assert result.proposal is None


def test_mock_provider_requires_explicit_fixture() -> None:
    context = TaskGenerationContext(
        issue=IssueCreate(title="Implement", description="Implement this safely."),
        repository=_repository(Path("."), []),
        source_files={},
        context_file_count=0,
        context_bytes=0,
    )

    result = MockTaskGenerationProvider().generate(context, 1)
    fixed = MockTaskGenerationProvider(_proposal()).generate(context, 1)

    assert result.status == "unavailable"
    assert fixed.status == "proposed"
    assert fixed.provider_id == "mock-task-v1"


@pytest.mark.parametrize(
    "change",
    [
        {"path": "/tmp/escape.py", "action": "modify", "content": "x = 1\n"},
        {"path": "../escape.py", "action": "modify", "content": "x = 1\n"},
        {"path": ".env.local", "action": "create", "content": "TOKEN=bad\n"},
        {"path": "secrets/token.txt", "action": "create", "content": "bad\n"},
        {"path": "app.py", "action": "modify"},
        {"path": "old.py", "action": "rename"},
    ],
)
def test_task_proposal_rejects_unsafe_or_incomplete_changes(
    change: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        TaskProposal.model_validate(
            {
                "summary": "Change file",
                "explanation": "Update the implementation.",
                "changes": [change],
            }
        )


def test_task_proposal_rejects_duplicates_and_empty_proposals() -> None:
    valid_change = {
        "path": "app.py",
        "action": "modify",
        "content": "value = 1\n",
    }
    with pytest.raises(ValidationError):
        TaskProposal.model_validate(
            {
                "summary": "Update",
                "explanation": "Update.",
                "changes": [valid_change, valid_change],
            }
        )
    with pytest.raises(ValidationError):
        TaskProposal.model_validate(
            {"summary": "No changes", "explanation": "No change.", "changes": []}
        )


def test_context_is_bounded_deterministic_and_excludes_secrets_and_artifacts(
    tmp_path: Path,
) -> None:
    files = {
        "app/auth.py": 'api_key = "sample-secret-value-123"\n',
        "tests/test_auth.py": "def test_auth() -> None:\n    assert True\n",
        "README.md": "Authentication project.\n",
        ".env.local": "TOKEN=private-value\n",
        ".npmrc": "//registry.example/:_authToken=private-value\n",
        ".pypirc": "[pypi]\npassword = private-value\n",
        ".netrc": "machine example.com login user password private-value\n",
        ".docker/config.json": '{"auths": {"example.com": {"auth": "private-value"}}}\n',
        "terraform.tfstate": '{"password": "private-value"}\n',
        "secrets/credentials.txt": "private-value\n",
        "node_modules/package/index.js": "secret = true\n",
        "dist/bundle.js": "not source\n",
        "binary.dat": "\x00\x01",
    }
    for relative, content in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode())
    repo = _repository(tmp_path, list(files))
    issue = IssueCreate(
        title="Fix auth",
        description='Correct auth validation safely; password = "sample-issue-secret-123".',
    )

    context = build_task_context(
        issue, str(tmp_path), repo, max_file_bytes=128, max_total_bytes=160
    )
    repeated = build_task_context(
        issue, str(tmp_path), repo, max_file_bytes=128, max_total_bytes=160
    )

    assert context.source_files == repeated.source_files
    assert context.context_bytes <= 160
    assert ".env.local" not in context.repository.tracked_files
    assert ".npmrc" not in context.repository.tracked_files
    assert ".pypirc" not in context.repository.tracked_files
    assert ".netrc" not in context.repository.tracked_files
    assert ".docker/config.json" not in context.repository.tracked_files
    assert "terraform.tfstate" not in context.repository.tracked_files
    assert "secrets/credentials.txt" not in context.repository.tracked_files
    assert "node_modules/package/index.js" not in context.repository.tracked_files
    assert "dist/bundle.js" not in context.repository.tracked_files
    assert "sample-secret-value-123" not in str(context.source_files)
    assert "[REDACTED]" in context.source_files["app/auth.py"]
    assert "sample-issue-secret-123" not in context.issue.description
    assert "[REDACTED]" in context.issue.description


def test_context_redacts_compound_secret_variable_names(tmp_path: Path) -> None:
    source = (
        'AWS_SECRET_ACCESS_KEY = "aws-validation-secret-1234"\n'
        '"GITHUB_TOKEN": "ghp_0123456789abcdefghijkLMNOPQRST"\n'
    )
    (tmp_path / "cloud_settings.py").write_text(source, encoding="utf-8")
    context = build_task_context(
        IssueCreate(title="Inspect cloud credentials", description="Review credentials."),
        str(tmp_path),
        _repository(tmp_path, ["cloud_settings.py"]),
    )

    sanitized = context.source_files["cloud_settings.py"]
    assert "aws-validation-secret-1234" not in sanitized
    assert "ghp_0123456789abcdefghijkLMNOPQRST" not in sanitized
    assert sanitized.count("[REDACTED]") == 2


def test_context_rejects_traversal_and_symlink_files(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.py"
    outside.write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "escape.py").symlink_to(outside)
    repo = _repository(tmp_path, ["../outside.py", "escape.py"])

    context = build_task_context(
        IssueCreate(title="Inspect", description="Inspect safe source files."),
        str(tmp_path),
        repo,
    )

    assert context.source_files == {}


class _Response:
    def __init__(self) -> None:
        self.data = type(
            "ResponseData",
            (),
            {
                "content": json.dumps(
                    {
                        "status": "proposed",
                        "summary": "Fix the calculation.",
                        "explanation": "Use the expected result.",
                        "test_suggestions": ["Add a regression test."],
                        "changes": [
                            {
                                "path": "app.py",
                                "action": "modify",
                                "content": "def calculate() -> int:\n    return 2\n",
                            }
                        ],
                    }
                )
            },
        )()


class _Session:
    def __init__(self) -> None:
        self.prompt = ""

    async def send_and_wait(self, prompt: str, **kwargs: object) -> _Response:
        del kwargs
        self.prompt = prompt
        return _Response()

    async def disconnect(self) -> None:
        return None


class _Client:
    def __init__(self) -> None:
        self.session = _Session()

    async def start(self) -> None:
        return None

    async def create_session(self, **kwargs: object) -> _Session:
        del kwargs
        return self.session

    async def stop(self) -> None:
        return None


def test_copilot_task_adapter_uses_mocked_sdk_and_task_only_prompt() -> None:
    client = _Client()
    adapter = CopilotSDKTaskGenerationProvider(
        CopilotSDKRepairProvider(model="test-model", client_factory=lambda: client),
        model_id="test-model",
    )
    context = TaskGenerationContext(
        issue=IssueCreate(
            title="Fix calculation",
            description="Correct the calculation implementation.",
        ),
        repository=_repository(Path("demo"), ["app.py"]),
        source_files={"app.py": "def calculate():\n    return 1\n"},
        context_file_count=1,
        context_bytes=34,
    )

    result = adapter.generate(context, timeout_seconds=2)

    assert result.status == "proposed"
    assert result.provider_id == "copilot-sdk"
    assert result.model_id == "test-model"
    assert "initial implementation" in client.session.prompt
    assert "Do not use tools" in client.session.prompt


def test_mocked_sdk_malformed_task_proposal_fails_closed() -> None:
    class MalformedSession(_Session):
        async def send_and_wait(self, prompt: str, **kwargs: object) -> _Response:
            del prompt, kwargs
            response = _Response()
            response.data.content = '{"status":"proposed","summary":"bad","explanation":"bad path","changes":[{"path":"../escape.py","action":"modify","content":"x"}]}'
            return response

    class MalformedClient(_Client):
        def __init__(self) -> None:
            self.session = MalformedSession()

    adapter = CopilotSDKTaskGenerationProvider(
        CopilotSDKRepairProvider(client_factory=MalformedClient),
    )
    context = TaskGenerationContext(
        issue=IssueCreate(title="Fix", description="Fix this implementation safely."),
        repository=_repository(Path("demo"), ["app.py"]),
        source_files={},
        context_file_count=0,
        context_bytes=0,
    )

    result = adapter.generate(context, timeout_seconds=2)

    assert result.status == "malformed"
    assert result.proposal is None
