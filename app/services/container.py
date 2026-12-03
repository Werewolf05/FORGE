from __future__ import annotations

from dataclasses import dataclass

from app.agent.mock_provider import MockAIProvider
from app.agent.task_generation import (
    TaskGenerationProvider,
    create_task_generation_provider,
)
from app.config import Settings, load_settings
from app.db.database import Database
from app.repository.inspector import RepositoryInspector
from app.services.docker_service import DockerSandboxService
from app.services.issue_service import IssueService
from app.services.patch_service import PatchGenerationService
from app.services.task_service import TaskService
from app.services.verification_service import VerificationService
from app.services.worktree_manager import WorktreeManager
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.models import VGROPolicy
from app.vgro.recovery_tracker import RecoveryAttemptTracker


@dataclass
class AppServices:
    database: Database
    provider: MockAIProvider
    task_generation_provider: TaskGenerationProvider
    issue_service: IssueService
    repository_inspector: RepositoryInspector
    worktree_manager: WorktreeManager
    task_service: TaskService
    patch_service: PatchGenerationService
    verification_service: VerificationService
    vgro_engine: VGRODecisionEngine
    vgro_policy: VGROPolicy
    recovery_tracker: RecoveryAttemptTracker

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        vgro_policy: VGROPolicy | None = None,
    ) -> AppServices:
        config = settings or load_settings()
        worktrees = WorktreeManager()
        docker = DockerSandboxService()
        provider = MockAIProvider()
        database = Database(config.database_url)
        task_service = TaskService(database)
        task_generation_provider = create_task_generation_provider(
            config.task_provider,
            config.task_model,
            config.task_timeout_seconds,
        )
        return cls(
            database=database,
            provider=provider,
            task_generation_provider=task_generation_provider,
            issue_service=IssueService(),
            repository_inspector=RepositoryInspector(
                allowed_roots=config.allowed_repository_roots
            ),
            worktree_manager=worktrees,
            task_service=task_service,
            patch_service=PatchGenerationService(
                provider=task_generation_provider,
                worktree_manager=worktrees,
                attempt_recorder=task_service.store_generation_attempt,
            ),
            verification_service=VerificationService(docker),
            vgro_engine=VGRODecisionEngine(),
            vgro_policy=vgro_policy or VGROPolicy(),
            recovery_tracker=RecoveryAttemptTracker(
                attempt_loader=task_service.list_recovery_attempts,
                attempt_writer=task_service.store_recovery_attempt,
            ),
        )
