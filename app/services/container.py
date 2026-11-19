from __future__ import annotations

from dataclasses import dataclass

from app.agent.mock_provider import MockAIProvider
from app.agent.repair import RepairProvider
from app.agent.repair_providers import create_repair_provider
from app.config import Settings, load_settings
from app.db.database import DatabaseManager
from app.repository.inspector import RepositoryInspector
from app.services.docker_service import DockerSandboxService
from app.services.execution_service import TaskExecutionService
from app.services.issue_service import IssueService
from app.services.optimization_service import OptimizationService
from app.services.patch_service import PatchGenerationService
from app.services.recovery_orchestrator import RecoveryOrchestrator
from app.services.task_service import TaskService
from app.services.verification_service import VerificationService
from app.services.worktree_manager import WorktreeManager
from app.vgro.decision_engine import VGRODecisionEngine
from app.vgro.models import VGROPolicy


@dataclass
class AppServices:
    database: DatabaseManager
    provider: MockAIProvider
    issue_service: IssueService
    repository_inspector: RepositoryInspector
    worktree_manager: WorktreeManager
    task_service: TaskService
    patch_service: PatchGenerationService
    verification_service: VerificationService
    vgro_engine: VGRODecisionEngine
    vgro_policy: VGROPolicy
    recovery_orchestrator: RecoveryOrchestrator
    execution_service: TaskExecutionService
    optimization_service: OptimizationService

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        vgro_policy: VGROPolicy | None = None,
        repair_provider: RepairProvider | None = None,
    ) -> AppServices:
        config = settings or load_settings()
        database = DatabaseManager.from_env()
        database.init_db()
        worktrees = WorktreeManager()
        docker = DockerSandboxService()
        provider = MockAIProvider()
        task_service = TaskService(database)
        task_service.abort_interrupted_recovery_attempts(
            older_than_seconds=config.recovery_timeout_seconds + 60
        )
        decision_engine = VGRODecisionEngine()
        policy = vgro_policy or VGROPolicy(optimization_enabled=config.optimization_enabled)
        configured_repair_provider = repair_provider
        if configured_repair_provider is None and config.repair_provider.lower() != "unavailable":
            configured_repair_provider = create_repair_provider(
                config.repair_provider,
                model=config.repair_model,
                max_file_context_bytes=config.repair_context_file_bytes,
                max_total_context_bytes=config.repair_context_total_bytes,
            )
        patch_service = PatchGenerationService(
            provider=provider,
            worktree_manager=worktrees,
        )
        verification_service = VerificationService(docker)
        repository_inspector = RepositoryInspector(
            allowed_roots=config.allowed_repository_roots
        )
        recovery_orchestrator = RecoveryOrchestrator(
            task_service,
            patch_service,
            worktrees,
            verification_service,
            repository_inspector,
            decision_engine,
            policy,
            configured_repair_provider,
            max_attempts=config.max_recovery_attempts,
            wall_clock_limit_seconds=config.recovery_timeout_seconds,
            max_file_context_bytes=config.repair_context_file_bytes,
            max_total_context_bytes=config.repair_context_total_bytes,
        )
        return cls(
            database=database,
            provider=provider,
            issue_service=IssueService(),
            repository_inspector=repository_inspector,
            worktree_manager=worktrees,
            task_service=task_service,
            patch_service=patch_service,
            verification_service=verification_service,
            vgro_engine=decision_engine,
            vgro_policy=policy,
            recovery_orchestrator=recovery_orchestrator,
            execution_service=TaskExecutionService(
                task_service,
                repository_inspector,
                worktrees,
                patch_service,
                verification_service,
                decision_engine,
                policy,
                recovery_orchestrator,
                provider,
            ),
            optimization_service=OptimizationService(docker),
        )
