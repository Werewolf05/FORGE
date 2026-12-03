from __future__ import annotations

from typing import Any

from app.agent.task_generation import (
    ProposedFileChange,
    TaskGenerationContext,
    TaskGenerationProvider,
    TaskProposal,
)


class StaticTaskGenerationProvider(TaskGenerationProvider):
    """Test-only provider that returns exactly the supplied proposal."""

    identity = "test-fixture"
    model = "static"

    def __init__(self, proposal: dict[str, Any]) -> None:
        self.proposal = TaskProposal.model_construct(
            summary=proposal.get("summary", ""),
            explanation=proposal.get("explanation", ""),
            changes=[
                ProposedFileChange.model_construct(**change)
                for change in proposal.get("changes", [])
            ],
            test_suggestions=proposal.get("test_suggestions", []),
        )

    def availability(self) -> dict[str, str | bool]:
        return {"provider": self.identity, "model": self.model, "available": True}

    def generate_proposal(self, context: TaskGenerationContext) -> TaskProposal:
        return self.proposal.model_copy(deep=True)
