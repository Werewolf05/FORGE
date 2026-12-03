from __future__ import annotations

import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field


class GenerationAttemptRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: str = Field(default_factory=lambda: f"attempt-{uuid.uuid4().hex}")
    task_id: str
    provider_id: str
    provider_version: str
    model_id: str
    execution_status: str
    duration_ms: int | None = None
    context_sha256: str | None = None
    proposal_outcome: str
    error_category: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
