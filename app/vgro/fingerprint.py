from __future__ import annotations

import hashlib
import json
from typing import Any

from app.vgro.models import VGROEvidence, VGROPolicy


def evaluation_fingerprint(
    evidence: VGROEvidence,
    policy: VGROPolicy,
    retry_budget: int,
    repair_budget: int,
) -> str:
    """Hash stable evaluation inputs while deliberately omitting evidence timestamps."""
    task = evidence.task
    worktree = evidence.worktree
    patch = evidence.patch
    report = evidence.verification
    inputs: dict[str, Any] = {
        "task": None
        if task is None
        else {
            "task_id": task.task_id,
            "status": task.status.value,
            "base_commit_sha": task.base_commit_sha,
        },
        "worktree": None
        if worktree is None
        else {
            "task_id": worktree.task_id,
            "base_commit_sha": worktree.base_commit_sha,
            "dirty_repository": worktree.dirty_repository,
            "cleanup_completed": worktree.cleanup_completed,
        },
        "patch": None
        if patch is None
        else {
            "task_id": patch.task_id,
            "patch_id": patch.patch_id,
            "version": patch.version,
            "stored_sha256": patch.patch_sha256,
            "actual_sha256": hashlib.sha256(patch.diff.encode("utf-8")).hexdigest(),
            "patch_size": patch.patch_size,
            "changed_files": sorted(patch.changed_files),
            "file_changes": sorted(
                (
                    {
                        "status": change.status,
                        "path": change.path,
                        "previous_path": change.previous_path,
                    }
                    for change in patch.file_changes
                ),
                key=lambda item: (item["path"], item["previous_path"] or "", item["status"]),
            ),
            "changed_file_hashes": dict(sorted(patch.changed_file_hashes.items())),
        },
        "verification": None
        if report is None
        else {
            "task_id": report.task_id,
            "status": report.status.value,
            "docker_available": report.docker_available,
            "image_available": report.image_available,
            "checks": [
                {
                    "check_id": check.check_id,
                    "check_name": check.check_name,
                    "command": check.command,
                    "commands": check.commands,
                    "status": check.status.value,
                    "failure_classification": check.failure_classification.value,
                    "mandatory": check.mandatory,
                    "exit_code": check.exit_code,
                    "duration_ms": check.duration_ms,
                    "stdout_sha256": hashlib.sha256(check.stdout.encode("utf-8")).hexdigest(),
                    "stderr_sha256": hashlib.sha256(check.stderr.encode("utf-8")).hexdigest(),
                }
                for check in report.checks
            ],
        },
        "recovery_attempts": [
            {
                "task_id": attempt.task_id,
                "attempt_number": attempt.attempt_number,
                "attempt_type": attempt.attempt_type.value,
                "previous_decision": attempt.previous_decision.value,
                "triggering_reason_codes": [code.value for code in attempt.triggering_reason_codes],
                "result": attempt.result.value,
                "remaining_retry_budget": attempt.remaining_retry_budget,
                "remaining_repair_budget": attempt.remaining_repair_budget,
            }
            for attempt in evidence.recovery_attempts
        ],
        "policy": policy.model_dump(mode="json"),
        "budget": {"retry_remaining": retry_budget, "repair_remaining": repair_budget},
    }
    canonical = json.dumps(
        inputs,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
