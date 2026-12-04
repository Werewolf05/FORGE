from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Settings(BaseModel):
    """Application-level configuration for the platform foundation."""

    model_config = ConfigDict(extra="ignore")

    app_name: str = Field(default="asep")
    debug: bool = Field(default=False)
    environment: str = Field(default="development")
    auth_tokens: dict[str, str] = Field(default_factory=dict)
    allowed_repository_roots: list[str] = Field(
        default_factory=lambda: ["/tmp", "/home"],
    )
    worktree_root: str | None = Field(default=None)
    issue_max_length: int = Field(default=12000)
    max_recovery_attempts: int = Field(default=2, ge=1, le=10)
    recovery_timeout_seconds: int = Field(default=300, ge=1, le=1800)
    execution_lease_seconds: int = Field(default=30, ge=3, le=300)
    queue_max_concurrency: int = Field(default=2, ge=1, le=128)
    queue_max_per_repository: int = Field(default=1, ge=1, le=32)
    queue_max_crash_retries: int = Field(default=2, ge=0, le=5)
    repair_provider: str = Field(default="unavailable")
    repair_model: str = Field(default="auto")
    repair_context_file_bytes: int = Field(default=16_384, ge=1024, le=262_144)
    repair_context_total_bytes: int = Field(default=65_536, ge=4096, le=1_048_576)
    task_provider: str = Field(default="unavailable")
    task_model: str = Field(default="auto")
    task_timeout_seconds: float = Field(default=120, gt=0, le=600)
    task_context_file_bytes: int = Field(default=16_384, ge=1024, le=262_144)
    task_context_total_bytes: int = Field(default=65_536, ge=4096, le=1_048_576)
    optimization_enabled: bool = Field(default=False)
    telemetry_enabled: bool = Field(default=False)
    telemetry_endpoint: str | None = Field(default=None)

    @model_validator(mode="after")
    def validate_auth_configuration(self) -> Settings:
        if self.environment not in {"development", "production"}:
            raise ValueError("ASEP_ENV must be development or production.")
        if self.environment == "production" and (
            not self.auth_tokens or any(len(token) < 32 for token in self.auth_tokens.values())
        ):
            raise ValueError(
                "Production requires configured authentication tokens of at least 32 characters."
            )
        return self

    @classmethod
    def from_environment(cls) -> Settings:
        environment = os.getenv("ASEP_ENV", "development").lower()
        token_file = os.getenv("ASEP_AUTH_TOKENS_FILE")
        raw_tokens = (
            Path(token_file).read_text(encoding="utf-8")
            if token_file
            else os.getenv("ASEP_AUTH_TOKENS", "{}")
        )
        try:
            tokens = json.loads(raw_tokens)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "ASEP_AUTH_TOKENS must be a JSON object mapping user IDs to tokens."
            ) from exc
        if not isinstance(tokens, dict) or any(
            not isinstance(user_id, str)
            or not user_id
            or not isinstance(token, str)
            or not token.isascii()
            or len(token) < 32
            for user_id, token in tokens.items()
        ):
            raise ValueError(
                "ASEP_AUTH_TOKENS entries require user IDs and tokens of at least 32 characters."
            )
        if len(set(tokens.values())) != len(tokens):
            raise ValueError("ASEP_AUTH_TOKENS values must be unique per user.")
        if environment == "production" and not tokens:
            raise ValueError(
                "Production requires at least one configured ASEP_AUTH_TOKENS identity."
            )
        roots = [
            root.strip()
            for root in os.getenv("ASEP_ALLOWED_REPO_ROOTS", "/tmp,/home").split(",")
            if root.strip()
        ]
        return cls(
            environment=environment,
            auth_tokens=tokens,
            app_name=os.getenv("ASEP_APP_NAME", "asep"),
            debug=os.getenv("ASEP_DEBUG", "false").lower() == "true",
            allowed_repository_roots=roots or ["/tmp", "/home"],
            worktree_root=os.getenv("ASEP_WORKTREE_ROOT") or None,
            issue_max_length=int(os.getenv("ASEP_ISSUE_MAX_LENGTH", "12000")),
            max_recovery_attempts=int(os.getenv("ASEP_MAX_RECOVERY_ATTEMPTS", "2")),
            recovery_timeout_seconds=int(os.getenv("ASEP_RECOVERY_TIMEOUT_SECONDS", "300")),
            execution_lease_seconds=int(os.getenv("ASEP_EXECUTION_LEASE_SECONDS", "30")),
            queue_max_concurrency=int(os.getenv("ASEP_QUEUE_MAX_CONCURRENCY", "2")),
            queue_max_per_repository=int(os.getenv("ASEP_QUEUE_MAX_PER_REPOSITORY", "1")),
            queue_max_crash_retries=int(os.getenv("ASEP_QUEUE_MAX_CRASH_RETRIES", "2")),
            repair_provider=os.getenv("ASEP_REPAIR_PROVIDER", "unavailable"),
            repair_model=os.getenv("ASEP_REPAIR_MODEL", "auto"),
            repair_context_file_bytes=int(os.getenv("ASEP_REPAIR_CONTEXT_FILE_BYTES", "16384")),
            repair_context_total_bytes=int(os.getenv("ASEP_REPAIR_CONTEXT_TOTAL_BYTES", "65536")),
            task_provider=os.getenv("ASEP_TASK_PROVIDER", "unavailable").lower(),
            task_model=os.getenv("ASEP_TASK_MODEL", "auto"),
            task_timeout_seconds=float(os.getenv("ASEP_TASK_TIMEOUT_SECONDS", "120")),
            task_context_file_bytes=int(os.getenv("ASEP_TASK_CONTEXT_FILE_BYTES", "16384")),
            task_context_total_bytes=int(os.getenv("ASEP_TASK_CONTEXT_TOTAL_BYTES", "65536")),
            optimization_enabled=os.getenv("ASEP_OPTIMIZATION_ENABLED", "false").lower() == "true",
            telemetry_enabled=os.getenv("ASEP_TELEMETRY_ENABLED", "false").lower() == "true",
            telemetry_endpoint=os.getenv("ASEP_TELEMETRY_ENDPOINT") or None,
        )


def load_settings() -> Settings:
    return Settings.from_environment()


def normalize_repo_roots(paths: Sequence[str] | None = None) -> list[Path]:
    source = list(paths) if paths is not None else load_settings().allowed_repository_roots
    normalized: list[Path] = []
    for item in source:
        candidate = Path(item).expanduser().resolve(strict=False)
        if candidate not in normalized:
            normalized.append(candidate)
    return normalized
