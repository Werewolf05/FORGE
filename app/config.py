from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    """Application-level configuration for the platform foundation."""

    model_config = ConfigDict(extra="ignore")

    app_name: str = Field(default="asep")
    debug: bool = Field(default=False)
    allowed_repository_roots: list[str] = Field(
        default_factory=lambda: ["/tmp", "/home"],
    )
    issue_max_length: int = Field(default=12000)
    max_recovery_attempts: int = Field(default=2, ge=1, le=10)
    recovery_timeout_seconds: int = Field(default=300, ge=1, le=1800)
    repair_provider: str = Field(default="unavailable")
    repair_model: str = Field(default="auto")
    repair_context_file_bytes: int = Field(default=16_384, ge=1024, le=262_144)
    repair_context_total_bytes: int = Field(default=65_536, ge=4096, le=1_048_576)
    optimization_enabled: bool = Field(default=False)
    telemetry_enabled: bool = Field(default=False)
    telemetry_endpoint: str | None = Field(default=None)


def load_settings() -> Settings:
    raw_roots = os.getenv("ASEP_ALLOWED_REPO_ROOTS", "/tmp,/home")
    parsed_roots = [root.strip() for root in raw_roots.split(",") if root.strip()]
    return Settings(
        app_name=os.getenv("ASEP_APP_NAME", "asep"),
        debug=os.getenv("ASEP_DEBUG", "false").lower() == "true",
        allowed_repository_roots=parsed_roots if parsed_roots else ["/tmp", "/home"],
        issue_max_length=int(os.getenv("ASEP_ISSUE_MAX_LENGTH", "12000")),
        max_recovery_attempts=int(os.getenv("ASEP_MAX_RECOVERY_ATTEMPTS", "2")),
        recovery_timeout_seconds=int(os.getenv("ASEP_RECOVERY_TIMEOUT_SECONDS", "300")),
        repair_provider=os.getenv("ASEP_REPAIR_PROVIDER", "unavailable"),
        repair_model=os.getenv("ASEP_REPAIR_MODEL", "auto"),
        repair_context_file_bytes=int(os.getenv("ASEP_REPAIR_CONTEXT_FILE_BYTES", "16384")),
        repair_context_total_bytes=int(os.getenv("ASEP_REPAIR_CONTEXT_TOTAL_BYTES", "65536")),
        optimization_enabled=os.getenv("ASEP_OPTIMIZATION_ENABLED", "false").lower() == "true",
        telemetry_enabled=os.getenv("ASEP_TELEMETRY_ENABLED", "false").lower() == "true",
        telemetry_endpoint=os.getenv("ASEP_TELEMETRY_ENDPOINT") or None,
    )


def normalize_repo_roots(paths: Sequence[str] | None = None) -> list[Path]:
    source = list(paths) if paths is not None else load_settings().allowed_repository_roots
    normalized: list[Path] = []
    for item in source:
        candidate = Path(item).expanduser().resolve(strict=False)
        if candidate not in normalized:
            normalized.append(candidate)
    return normalized
