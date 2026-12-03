from __future__ import annotations

import threading
from collections.abc import Callable

from app.vgro.models import (
    RecoveryAttempt,
    RecoveryAttemptRequest,
    VGROAttemptType,
    VGROPolicy,
)


class RecoveryAttemptTracker:
    """Thread-safe record of explicitly started, policy-bounded recovery attempts."""

    def __init__(
        self,
        attempt_loader: Callable[[str], list[RecoveryAttempt]] | None = None,
        attempt_writer: Callable[[RecoveryAttemptRequest, VGROPolicy], RecoveryAttempt] | None = None,
    ) -> None:
        self._attempts: dict[str, list[RecoveryAttempt]] = {}
        self._lock = threading.RLock()
        self._attempt_loader = attempt_loader
        self._attempt_writer = attempt_writer

    def list_attempts(self, task_id: str) -> list[RecoveryAttempt]:
        if self._attempt_loader is not None:
            return [
                attempt.model_copy(deep=True)
                for attempt in self._attempt_loader(task_id)
            ]
        with self._lock:
            return [
                attempt.model_copy(deep=True)
                for attempt in self._attempts.get(task_id, [])
            ]

    def record_attempt(
        self,
        request: RecoveryAttemptRequest,
        policy: VGROPolicy,
    ) -> RecoveryAttempt:
        if request.previous_decision.value != request.attempt_type.value:
            raise ValueError("Attempt type must match the preceding VGRO decision.")
        if not request.triggering_reason_codes:
            raise ValueError("A recovery attempt requires at least one triggering reason.")

        with self._lock:
            if self._attempt_writer is not None:
                return self._attempt_writer(request, policy).model_copy(deep=True)
            attempts = self._attempts.setdefault(request.task_id, [])
            type_count = sum(
                attempt.attempt_type == request.attempt_type for attempt in attempts
            )
            budget = (
                policy.max_retry_attempts
                if request.attempt_type == VGROAttemptType.RETRY
                else policy.max_repair_attempts
            )
            if type_count >= budget:
                raise ValueError(
                    f"The {request.attempt_type.value.lower()} attempt budget is exhausted."
                )

            next_attempt_number = len(attempts) + 1
            retry_count = sum(
                attempt.attempt_type == VGROAttemptType.RETRY for attempt in attempts
            ) + (request.attempt_type == VGROAttemptType.RETRY)
            repair_count = sum(
                attempt.attempt_type == VGROAttemptType.REPAIR for attempt in attempts
            ) + (request.attempt_type == VGROAttemptType.REPAIR)

            attempt = RecoveryAttempt(
                task_id=request.task_id,
                attempt_number=next_attempt_number,
                attempt_type=request.attempt_type,
                previous_decision=request.previous_decision,
                triggering_reason_codes=request.triggering_reason_codes,
                result=request.result,
                remaining_retry_budget=max(0, policy.max_retry_attempts - retry_count),
                remaining_repair_budget=max(0, policy.max_repair_attempts - repair_count),
            )
            attempts.append(attempt)
            return attempt.model_copy(deep=True)
