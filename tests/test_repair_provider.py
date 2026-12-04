from __future__ import annotations

import asyncio
import time

from app.agent.repair import (
    RepairChange,
    RepairContext,
    RepairProposal,
    RepairTaskContext,
    normalize_repair_proposal,
)
from app.agent.repair_providers import (
    CopilotSDKRepairProvider,
    MockRepairProvider,
    UnavailableRepairProvider,
    create_repair_provider,
)


class _Response:
    class data:
        content = '{"status":"proposed","summary":"fix","changes":[{"path":"main.py","action":"modify","content":"x = 2\\n"}]}'


class _Session:
    def __init__(self) -> None:
        self.prompt = ""

    async def send_and_wait(self, prompt: str, **kwargs: object) -> _Response:
        self.prompt = prompt
        return _Response()

    async def disconnect(self) -> None:
        return None


class _Client:
    def __init__(self) -> None:
        self.options: dict[str, object] = {}
        self.session = _Session()

    async def start(self) -> None:
        return None

    async def create_session(self, **kwargs: object) -> _Session:
        self.options = kwargs
        return self.session

    async def stop(self) -> None:
        return None


def _context() -> RepairContext:
    from app.agent.repair import (
        RepairCheckEvidence,
        RepairVerificationEvidence,
    )
    from app.models.issue import RepositoryInspectionResult
    from app.models.task import (
        CheckStatus,
        FailureClassification,
        LifecycleStatus,
        ReportStatus,
    )

    check = RepairCheckEvidence(
        check_id="pytest",
        check_name="pytest",
        status=CheckStatus.FAIL,
        failure_classification=FailureClassification.RECOVERABLE_CORRECTNESS,
        exit_code=1,
    )
    return RepairContext(
        task=RepairTaskContext("task-1", "Fix", "Fix the issue.", LifecycleStatus.FAILED, "abc"),
        repository=RepositoryInspectionResult(
            repository_name="repo",
            display_path="repo",
            git_initialized=True,
            status_summary="",
            tracked_files=["main.py"],
            language_summary={"Python": 1},
            test_files=[],
            summary="repo",
        ),
        verification=RepairVerificationEvidence(
            "report-1", ReportStatus.FAILED, "failed", (check,)
        ),
        failed_checks=(check,),
        allowed_paths=("main.py",),
        patch_constraints={"max_patch_size_bytes": 1024},
    )


def test_mock_provider_is_deterministic_and_proposal_only() -> None:
    proposal = RepairProposal(
        status="proposed",
        provider_id="fixture-provider",
        summary="Fix the fixture value.",
        changes=(RepairChange(path="main.py", action="modify", content="x = 2\n"),),
    )
    provider = MockRepairProvider(proposal=proposal)
    first = provider.propose_repair(_context(), 10)
    second = provider.propose_repair(_context(), 10)

    assert first == second
    assert isinstance(first, RepairProposal)
    assert first.status == "proposed"
    assert first.changes[0].path == "main.py"


def test_mock_repair_provider_without_fixture_is_unavailable() -> None:
    result = MockRepairProvider().propose_repair(_context(), 10)

    assert result.status == "unavailable"
    assert result.provider_id == "mock-repair-v1"


def test_unavailable_provider_is_explicit() -> None:
    provider = UnavailableRepairProvider()
    result = provider.propose_repair(_context(), 10)

    assert result.status == "unavailable"
    assert result.reason
    assert create_repair_provider("unavailable").provider_id == "unavailable"


def test_legacy_and_malformed_outputs_are_normalized() -> None:
    legacy = normalize_repair_proposal(
        {
            "provider": "legacy",
            "status": "accepted",
            "summary": "candidate",
            "changes": [{"path": "main.py", "action": "modify", "content": "x = 1\n"}],
        }
    )
    malformed = normalize_repair_proposal({"status": "accepted", "changes": [{}]})

    assert legacy.status == "proposed"
    assert legacy.provider_id == "legacy"
    assert malformed.status == "malformed"


def test_common_normalizer_rejects_empty_and_invalid_proposals() -> None:
    empty = normalize_repair_proposal(
        RepairProposal(status="proposed", provider_id="test", summary="fix")
    )
    invalid = normalize_repair_proposal(
        RepairProposal(
            status="proposed",
            provider_id="test",
            summary="fix",
            changes=(RepairChange(path="main.py", action="execute", content="x"),),  # type: ignore[arg-type]
        )
    )

    assert empty.status == "malformed"
    assert invalid.status == "malformed"


def test_copilot_sdk_adapter_is_toolless_and_structured() -> None:
    client = _Client()
    provider = CopilotSDKRepairProvider(client_factory=lambda: client)

    result = provider.propose_repair(_context(), timeout_seconds=2)

    assert result.status == "proposed"
    assert result.provider_id == "copilot-sdk"
    assert client.options["available_tools"] == []
    assert client.options["tools"] == []
    assert "main.py" in client.session.prompt


def test_copilot_sdk_authentication_failure_fails_closed() -> None:
    class Unauthenticated(_Client):
        async def start(self) -> None:
            raise RuntimeError("authentication required")

    result = CopilotSDKRepairProvider(
        client_factory=Unauthenticated,
    ).propose_repair(_context(), timeout_seconds=2)

    assert result.status == "unavailable"
    assert "authentication" in (result.reason or "").lower()


def test_copilot_sdk_rejects_empty_and_incomplete_proposals() -> None:
    provider = CopilotSDKRepairProvider(client_factory=_Client)

    empty = provider._parse_response('{"status":"proposed","summary":"no change","changes":[]}')
    incomplete = provider._parse_response(
        '{"status":"proposed","summary":"fix","changes":[{"path":"main.py","action":"modify"}]}'
    )

    assert empty.status == "malformed"
    assert incomplete.status == "malformed"


def test_copilot_sdk_timeout_returns_without_waiting_for_stuck_worker() -> None:
    class SlowSession(_Session):
        async def send_and_wait(self, prompt: str, **kwargs: object) -> _Response:
            await asyncio.sleep(0.2)
            return _Response()

    class SlowClient(_Client):
        def __init__(self) -> None:
            super().__init__()
            self.session = SlowSession()

    started = time.monotonic()
    result = CopilotSDKRepairProvider(client_factory=SlowClient).propose_repair(
        _context(), timeout_seconds=0.02
    )
    elapsed = time.monotonic() - started

    assert result.status == "unavailable"
    assert "timed out" in (result.reason or "").lower()
    assert elapsed < 0.15
