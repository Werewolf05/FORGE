from __future__ import annotations

from app.agent.repair import RepairChange, RepairContext, RepairProposal
from app.agent.task_generation import (
    TaskGenerationContext,
    TaskGenerationResult,
    TaskProposal,
)

_TASK_PROPOSALS = {
    "simple-bug": TaskProposal(
        summary="Use true division for the divide helper.",
        explanation="The implementation currently performs integer division.",
        changes=[
            {
                "path": "bug.py",
                "action": "modify",
                "content": "def divide(a: int, b: int) -> float:\n    return a / b\n",
            }
        ],
    ),
    "feature": TaskProposal(
        summary="Add a safe remove operation to Cart.",
        explanation="Remove one matching item and leave the cart unchanged if absent.",
        changes=[
            {
                "path": "cart.py",
                "action": "modify",
                "content": (
                    "class Cart:\n"
                    "    def __init__(self) -> None:\n"
                    "        self.items = []\n\n"
                    "    def add(self, name: str) -> None:\n"
                    "        self.items.append(name)\n\n"
                    "    def remove(self, name: str) -> None:\n"
                    "        if name in self.items:\n"
                    "            self.items.remove(name)\n"
                ),
            }
        ],
    ),
    "test-failure": TaskProposal(
        summary="Correct addition to use the sum of its operands.",
        explanation="The existing function subtracts instead of adding.",
        changes=[
            {
                "path": "calculator.py",
                "action": "modify",
                "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
            }
        ],
    ),
    "regression": TaskProposal(
        summary="Handle None as an empty parser input.",
        explanation="Preserve current string behavior while adding a None case.",
        changes=[
            {
                "path": "parser.py",
                "action": "modify",
                "content": (
                    "def normalize(value: str | None) -> str:\n"
                    "    if value is None:\n"
                    '        return ""\n'
                    "    return value.strip().upper()\n"
                ),
            },
            {
                "path": "test_parser.py",
                "action": "modify",
                "content": (
                    "from parser import normalize\n\n"
                    "def test_normalize() -> None:\n"
                    '    assert normalize("  hello  ") == "HELLO"\n\n'
                    "def test_empty() -> None:\n"
                    '    assert normalize("") == ""\n\n'
                    "def test_none_is_empty() -> None:\n"
                    '    assert normalize(None) == ""\n'
                ),
            },
        ],
    ),
    "verification-failure": TaskProposal(
        summary="Return the expected healthy status.",
        explanation="The current implementation returns the wrong service state.",
        changes=[
            {
                "path": "service.py",
                "action": "modify",
                "content": 'def status() -> str:\n    return "healthy"\n',
            }
        ],
    ),
}


class PilotTaskGenerationProvider:
    provider_id = "test-pilot-task-provider"
    timeout_seconds = 10.0
    max_file_context_bytes = 16_384
    max_total_context_bytes = 65_536

    def availability(self) -> tuple[bool, str]:
        return True, "Test-only pilot fixtures are loaded."

    def generate(
        self, context: TaskGenerationContext, timeout_seconds: float
    ) -> TaskGenerationResult:
        del timeout_seconds
        proposal = _TASK_PROPOSALS.get(context.repository.repository_name)
        if proposal is None:
            return TaskGenerationResult(
                status="unavailable",
                provider_id=self.provider_id,
                duration_ms=0,
                error_category="fixture_not_found",
                safe_message="No deterministic fixture exists for this pilot.",
            )
        return TaskGenerationResult(
            status="proposed",
            provider_id=self.provider_id,
            model_id="test-fixture",
            duration_ms=0,
            proposal=proposal,
        )


class PilotRepairProvider:
    provider_id = "test-pilot-repair-provider"

    def propose_repair(self, context: RepairContext, timeout_seconds: float) -> RepairProposal:
        del timeout_seconds
        if context.task.title == "verification-failure":
            return RepairProposal(
                status="proposed",
                provider_id=self.provider_id,
                model_id="test-fixture",
                summary="Restore the healthy service response.",
                changes=(
                    RepairChange(
                        path="service.py",
                        action="modify",
                        content='def status() -> str:\n    return "healthy"\n',
                    ),
                ),
            )
        return RepairProposal(
            status="refused",
            provider_id=self.provider_id,
            reason="No pilot repair is defined for this task.",
        )
