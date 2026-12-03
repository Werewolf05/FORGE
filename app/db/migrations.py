from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    insert,
    select,
)
from sqlalchemy.engine import Engine

metadata = MetaData()

schema_migrations = Table(
    "asep_schema_migrations",
    metadata,
    Column("version", Integer, primary_key=True),
)
tasks = Table(
    "asep_tasks",
    metadata,
    Column("task_id", String(80), primary_key=True),
    Column("data", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
worktrees = Table(
    "asep_worktrees",
    metadata,
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), primary_key=True),
    Column("data", JSON, nullable=False),
)
patches = Table(
    "asep_patches",
    metadata,
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), primary_key=True),
    Column("data", JSON, nullable=False),
)
verification_reports = Table(
    "asep_verification_reports",
    metadata,
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), primary_key=True),
    Column("data", JSON, nullable=False),
)
patch_history = Table(
    "asep_patch_history",
    metadata,
    Column("patch_id", String(120), primary_key=True),
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True),
    Column("data", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
verification_history = Table(
    "asep_verification_history",
    metadata,
    Column("report_id", String(120), primary_key=True),
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True),
    Column("data", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
vgro_decisions = Table(
    "asep_vgro_decisions",
    metadata,
    Column("decision_id", String(80), primary_key=True),
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True),
    Column("data", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
latest_vgro_decisions = Table(
    "asep_latest_vgro_decisions",
    metadata,
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), primary_key=True),
    Column("data", JSON, nullable=False),
)
generation_attempts = Table(
    "asep_generation_attempts",
    metadata,
    Column("attempt_id", String(80), primary_key=True),
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True),
    Column("provider_id", String(120), nullable=False),
    Column("provider_version", String(80), nullable=False),
    Column("model_id", String(120), nullable=False),
    Column("execution_status", String(60), nullable=False),
    Column("duration_ms", Integer),
    Column("context_sha256", String(64)),
    Column("proposal_outcome", String(60), nullable=False),
    Column("error_category", String(80)),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
execution_events = Table(
    "asep_execution_events",
    metadata,
    Column("event_id", Integer, primary_key=True, autoincrement=True),
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True),
    Column("stage", String(80), nullable=False),
    Column("status", String(80), nullable=False),
    Column("details", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
recovery_attempts = Table(
    "asep_recovery_attempts",
    metadata,
    Column("attempt_id", String(80), primary_key=True),
    Column("task_id", String(80), ForeignKey("asep_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True),
    Column("attempt_number", Integer, nullable=False),
    Column("attempt_type", String(20), nullable=False),
    Column("data", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


def _migration_1(engine: Engine) -> None:
    metadata.create_all(engine)


def _migration_2(engine: Engine) -> None:
    patch_history.create(engine, checkfirst=True)
    verification_history.create(engine, checkfirst=True)


MIGRATIONS: tuple[tuple[int, Callable[[Engine], None]], ...] = (
    (1, _migration_1),
    (2, _migration_2),
)


def run_migrations(engine: Engine) -> None:
    schema_migrations.create(engine, checkfirst=True)
    with engine.begin() as connection:
        applied = set(connection.execute(select(schema_migrations.c.version)).scalars())
    for version, migration in MIGRATIONS:
        if version in applied:
            continue
        migration(engine)
        with engine.begin() as connection:
            connection.execute(insert(schema_migrations).values(version=version))
