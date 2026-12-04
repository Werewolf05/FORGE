from __future__ import annotations

import json
import os

from app.agent.task_generation import TaskGenerationContext
from app.config import load_settings
from app.models.issue import IssueCreate, RepositoryInspectionResult
from app.services.container import _create_task_generation_provider


def main() -> int:
    if os.getenv("ASEP_ALLOW_LIVE_COPILOT_SMOKE_TEST", "").casefold() != "true":
        print(
            "Live Copilot smoke test not run. Set "
            "ASEP_ALLOW_LIVE_COPILOT_SMOKE_TEST=true to explicitly opt in."
        )
        return 2

    settings = load_settings()
    if settings.task_provider != "copilot_sdk":
        print("Set ASEP_TASK_PROVIDER=copilot_sdk before opting in.")
        return 2

    provider = _create_task_generation_provider(settings)
    available, message = provider.availability()
    if not available:
        print(json.dumps({"provider": provider.provider_id, "status": "unavailable", "message": message}))
        return 1

    context = TaskGenerationContext(
        issue=IssueCreate(
            title="Smoke test proposal",
            description="Return a minimal proposal that adds a Python constant named ASEP_SMOKE_TEST.",
        ),
        repository=RepositoryInspectionResult(
            repository_name="asep-smoke-test",
            display_path="asep-smoke-test",
            git_initialized=True,
            status_summary="",
            tracked_files=["smoke.py"],
            language_summary={"python": 1},
            test_files=[],
            summary="Synthetic, empty repository context for provider smoke testing.",
        ),
        source_files={"smoke.py": ""},
        context_file_count=1,
        context_bytes=0,
    )
    result = provider.generate(context, settings.task_timeout_seconds)
    print(
        json.dumps(
            {
                "provider_id": result.provider_id,
                "provider_version": result.provider_version,
                "model_id": result.model_id,
                "status": result.status,
                "duration_ms": result.duration_ms,
                "error_category": result.error_category,
                "proposal_change_count": len(result.proposal.changes)
                if result.proposal
                else 0,
            },
            sort_keys=True,
        )
    )
    return 0 if result.status == "proposed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
