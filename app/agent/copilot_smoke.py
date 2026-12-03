from __future__ import annotations

import os
import uuid
from pathlib import Path

from app.agent.task_generation import (
    CopilotSDKTaskGenerationProvider,
    RepositoryContextBuilder,
)
from app.config import load_settings
from app.models.issue import IssueCreate
from app.models.task import EngineeringTask


def main() -> None:
    if os.getenv("ASEP_COPILOT_SMOKE_TEST") != "1":
        raise SystemExit("Set ASEP_COPILOT_SMOKE_TEST=1 to explicitly allow a live Copilot request.")
    settings = load_settings()
    if settings.task_provider not in {"copilot", "copilot-sdk"}:
        raise SystemExit("Set ASEP_TASK_PROVIDER=copilot-sdk before running the live smoke test.")
    repository = Path.cwd().resolve(strict=True)
    issue = IssueCreate(
        title="Propose a minimal README improvement",
        description=(
            "Suggest one small, useful documentation-only improvement to the repository "
            "README. Return a proposal only; do not claim that it has been applied or verified."
        ),
    )
    task = EngineeringTask(
        task_id=f"task-{uuid.uuid4().hex}",
        title=issue.title,
        description=issue.description,
        repository_path=str(repository),
        worktree_path=str(repository),
    )
    context = RepositoryContextBuilder().build(issue, task)
    provider = CopilotSDKTaskGenerationProvider(
        model=settings.task_model,
        timeout_seconds=settings.task_timeout_seconds,
    )
    proposal = provider.generate_proposal(context)
    print("Live Copilot proposal received; it was not applied or verified.")
    print(f"Summary: {proposal.summary}")
    print("Proposed paths: " + ", ".join(change.path for change in proposal.changes))


if __name__ == "__main__":
    main()
