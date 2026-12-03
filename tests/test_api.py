from fastapi.testclient import TestClient

from app.agent.task_generation import UnavailableTaskGenerationProvider
from app.main import app
from tests.fixtures.task_generation import StaticTaskGenerationProvider

client = TestClient(app)


def test_health_endpoint() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    response_payload = response.json()
    assert response_payload["status"] == "ok"
    assert response_payload["service"] == "ASEP"


def test_readiness_and_request_correlation() -> None:
    import re

    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        ready = test_client.get("/ready")
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready", "database": "available"}
        response = test_client.get("/health", headers={"X-Request-ID": "test-request-1"})
    assert response.headers["x-request-id"] == "test-request-1"
    invalid_id = client.get("/health", headers={"X-Request-ID": "bad\nid"})
    assert re.fullmatch(r"[a-f0-9]{32}", invalid_id.headers["x-request-id"])


def test_api_token_protects_routes_but_preserves_health(monkeypatch) -> None:
    import app.main as main_module

    token = "test-api-token-" + "a" * 32
    monkeypatch.setattr(main_module.settings, "api_token", token)
    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/tasks").status_code == 401
    authorized = client.get(
        "/api/v1/tasks", headers={"Authorization": f"Bearer {token}"}
    )
    assert authorized.status_code == 200


def test_mutating_api_rate_limit(monkeypatch) -> None:
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "api_token", None)
    monkeypatch.setattr(main_module.settings, "api_rate_limit_per_minute", 1)
    with main_module.app.state.request_buckets_lock:
        main_module.app.state.request_buckets.clear()
    payload = {
        "title": "Rate limit test",
        "description": "Exercise the API rate limit with deterministic requests.",
    }
    assert client.post("/api/v1/issues", json=payload).status_code == 200
    throttled = client.post("/api/v1/issues", json=payload)
    assert throttled.status_code == 429
    assert throttled.headers["retry-after"] == "60"
    monkeypatch.setattr(main_module.settings, "api_rate_limit_per_minute", 60)
    with main_module.app.state.request_buckets_lock:
        main_module.app.state.request_buckets.clear()


def test_metrics_api_reports_real_persisted_counts() -> None:
    response = client.get("/api/v1/metrics")
    assert response.status_code == 200
    metrics = response.json()
    assert isinstance(metrics["task_count"], int)
    assert "metric_source" in metrics
    assert metrics["false_accept_rate"] is None
    assert metrics["false_rejection_rate"] is None


def test_task_generation_status_reports_selected_provider(monkeypatch) -> None:
    monkeypatch.setattr(
        app.state.services,
        "task_generation_provider",
        UnavailableTaskGenerationProvider(),
    )
    response = client.get("/api/v1/task-generation/status")
    assert response.status_code == 200
    assert response.json() == {
        "provider": "unavailable",
        "model": "none",
        "version": "1",
        "available": False,
    }


def test_execute_task_provider_unavailable_fails_closed(tmp_path, monkeypatch) -> None:
    import subprocess

    repo_path = tmp_path / "unavailable-provider-repo"
    repo_path.mkdir()
    subprocess.run(["git", "init", str(repo_path)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "user.name", "API Test"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "user.email", "api@example.com"],
        check=True,
    )
    (repo_path / "src.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )

    services = app.state.services
    provider = UnavailableTaskGenerationProvider()
    monkeypatch.setattr(services, "task_generation_provider", provider)
    monkeypatch.setattr(services.patch_service, "provider", provider)
    response = client.post(
        "/api/v1/tasks/execute",
        json={
            "title": "Make a safe change",
            "description": "Make a small change using the configured task provider.",
            "repository_path": str(repo_path),
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["task"]["status"] == "FAILED"
    assert result["patch"] is None
    assert result["latest_vgro_decision"]["decision"] != "ACCEPT"
    assert result["generation_attempts"][0]["error_category"] == "provider_unavailable"
    assert result["generation_attempts"][0]["proposal_outcome"] == "not_generated"


def test_issue_submission_endpoint() -> None:
    response = client.post(
        "/api/v1/issues",
        json={
            "title": "Fix login validation",
            "description": "The login form accepts empty usernames. Add validation and a regression test.",
            "tags": ["bug", "auth"],
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["issue"]["title"] == "Fix login validation"
    assert payload["issue"]["description"].startswith("The login form accepts empty usernames")
    assert payload["issue"]["tags"] == ["bug", "auth"]


def test_repository_inspection_endpoint(tmp_path) -> None:
    repo_path = tmp_path / "demo-repo"
    repo_path.mkdir()
    import subprocess

    subprocess.run(["git", "init", str(repo_path)], check=True, capture_output=True)
    (repo_path / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (repo_path / "tests").mkdir()
    (repo_path / "tests" / "test_main.py").write_text("def test_true():\n    assert True\n", encoding="utf-8")

    response = client.post(
        "/api/v1/repositories/inspect",
        json={"repository_path": str(repo_path)},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["repository"]["repository_name"] == "demo-repo"
    assert payload["repository"]["git_initialized"] is True
    assert payload["repository"]["test_files"]


def test_planning_endpoint(tmp_path) -> None:
    repo_path = tmp_path / "demo-repo"
    repo_path.mkdir()
    import subprocess

    subprocess.run(["git", "init", str(repo_path)], check=True, capture_output=True)
    (repo_path / "service.py").write_text("value = 1\n", encoding="utf-8")

    response = client.post(
        "/api/v1/agent/plan",
        json={
            "title": "Fix service bug",
            "description": "The service should reject invalid input and include a regression check.",
            "repository_path": str(repo_path),
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["plan"]["provider"] == "mock-ai-v1"
    assert payload["plan"]["status"] == "ready"
    assert payload["repository"]["repository_name"] == "demo-repo"


def test_patch_and_evidence_endpoints_return_stored_artifacts(tmp_path, monkeypatch) -> None:
    import subprocess

    repo_path = tmp_path / "patch-repo"
    repo_path.mkdir()
    subprocess.run(["git", "init", str(repo_path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_path), "config", "user.name", "API Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "user.email", "api@example.com"],
        check=True,
    )
    (repo_path / "main.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )

    provider = StaticTaskGenerationProvider(
        {
            "summary": "Add a test helper.",
            "explanation": "A deterministic proposal explicitly supplied by this test.",
            "changes": [
                {
                    "path": "helper.py",
                    "action": "create",
                    "content": "def helper():\n    return True\n",
                }
            ],
        }
    )
    services = app.state.services
    monkeypatch.setattr(services, "task_generation_provider", provider)
    monkeypatch.setattr(services.patch_service, "provider", provider)

    response = client.post(
        "/api/v1/agent/patch",
        json={
            "title": "Add helper",
            "description": "Add a simple helper to the project.",
            "repository_path": str(repo_path),
        },
    )
    assert response.status_code == 200
    result = response.json()
    task_id = result["task_id"]
    assert result["patch"]["patch_sha256"]
    assert result["patch"]["provider_id"] == "test-fixture"
    assert result["patch"]["provider_version"] == "1"
    assert result["patch"]["context_sha256"]
    assert result["patch"]["generation_duration_ms"] >= 0
    assert str(repo_path) not in str(result["task"])

    evidence = client.get(f"/api/v1/tasks/{task_id}/evidence")
    assert evidence.status_code == 200
    evidence_payload = evidence.json()
    assert evidence_payload["patch"]["task_id"] == task_id
    assert evidence_payload["worktree"]["task_id"] == task_id
    assert evidence_payload["verification"] is None
    assert str(repo_path) not in str(evidence_payload["task"])

    from app.models.task import ReportStatus
    from app.services.verification_service import VerificationService

    class DockerUnavailable:
        image = "missing-test-image"

        def is_available(self) -> bool:
            return False

        def image_available(self) -> bool:
            return False

    monkeypatch.setattr(
        services,
        "verification_service",
        VerificationService(DockerUnavailable()),
    )
    verification = client.post(
        "/api/v1/verification/run",
        json={"task_id": task_id},
    )
    assert verification.status_code == 200
    assert verification.json()["status"] == ReportStatus.BLOCKED.value
    evidence = client.get(f"/api/v1/tasks/{task_id}/evidence")
    assert evidence.json()["verification"]["status"] == ReportStatus.BLOCKED.value
    assert evidence.json()["task"]["status"] == ReportStatus.BLOCKED.value


def test_rejected_patch_leaves_task_rejected(tmp_path, monkeypatch) -> None:
    import subprocess

    repo_path = tmp_path / "rejected-repo"
    repo_path.mkdir()
    subprocess.run(["git", "init", str(repo_path)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "user.name", "API Test"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "user.email", "api@example.com"],
        check=True,
    )
    (repo_path / "main.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )
    provider = StaticTaskGenerationProvider(
        {
            "summary": "Modify a missing file.",
            "explanation": "This validly shaped fixture targets a file absent from the repository.",
            "changes": [
                {"path": "missing.py", "action": "modify", "content": "value = 1\n"}
            ],
        }
    )
    services = app.state.services
    monkeypatch.setattr(services, "task_generation_provider", provider)
    monkeypatch.setattr(services.patch_service, "provider", provider)

    response = client.post(
        "/api/v1/agent/patch",
        json={
            "title": "Reject unsafe patch",
            "description": "This request tests a rejected patch proposal.",
            "repository_path": str(repo_path),
        },
    )
    assert response.status_code == 422
    task_id = response.json()["detail"]["task_id"]
    task = client.get(f"/api/v1/tasks/{task_id}")
    assert task.status_code == 200
    assert task.json()["status"] == "REJECTED"
    assert task.json()["metadata"]["proposal_status"] == "rejected"
    assert str(repo_path) not in str(task.json())
    record = app.state.services.task_service.get_worktree(task_id)
    assert app.state.services.worktree_manager.cleanup_worktree(record) is True


def test_task_endpoints_validate_task_ids() -> None:
    assert client.get("/api/v1/tasks/not-a-task-id").status_code == 422
    assert client.get("/api/v1/tasks/not-a-task-id/evidence").status_code == 422


def test_execute_task_runs_authorized_repair_and_reverification(tmp_path, monkeypatch) -> None:
    import subprocess

    from app.agent.task_generation import TaskGenerationContext, TaskGenerationProvider
    from app.models.task import (
        CheckStatus,
        FailureClassification,
        ReportStatus,
        VerificationCheck,
        VerificationReport,
    )
    from app.vgro.models import VGROPolicy

    repo_path = tmp_path / "execute-repo"
    repo_path.mkdir()
    subprocess.run(["git", "init", str(repo_path)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "user.name", "API Test"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "user.email", "api@example.com"],
        check=True,
    )
    (repo_path / "src.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo_path), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )

    class ProposalSequence(TaskGenerationProvider):
        identity = "test-fixture"
        model = "sequence"

        def __init__(self) -> None:
            self.proposals = iter(
                [
                    {
                        "summary": "Change the source value.",
                        "explanation": "Initial deterministic task proposal.",
                        "changes": [
                            {"action": "modify", "path": "src.py", "content": "value = 2\n"}
                        ],
                    },
                    {
                        "summary": "Repair the source value.",
                        "explanation": "Deterministic authorized recovery proposal.",
                        "changes": [
                            {"action": "modify", "path": "src.py", "content": "value = 3\n"}
                        ],
                    },
                ]
            )

        def availability(self) -> dict[str, str | bool]:
            return {"provider": self.identity, "model": self.model, "available": True}

        def generate_proposal(self, context: TaskGenerationContext):
            return next(self.proposals)

    services = app.state.services
    provider = ProposalSequence()
    monkeypatch.setattr(services, "task_generation_provider", provider)
    monkeypatch.setattr(services.patch_service, "provider", provider)
    monkeypatch.setattr(services, "vgro_policy", VGROPolicy())
    verification_count = 0

    def verify(task_id, worktree_path, patch):
        nonlocal verification_count
        verification_count += 1
        failed = verification_count == 1
        checks = [
            VerificationCheck(
                check_id=check_id,
                check_name=check_id,
                command=[check_id],
                status=(
                    CheckStatus.FAIL
                    if failed and check_id == "docker-pytest"
                    else CheckStatus.PASS
                ),
                failure_classification=(
                    FailureClassification.RECOVERABLE_CORRECTNESS
                    if failed and check_id == "docker-pytest"
                    else FailureClassification.UNKNOWN
                ),
                exit_code=1 if failed and check_id == "docker-pytest" else 0,
            )
            for check_id in (
                "changed-paths",
                "patch-integrity",
                "docker-pytest",
                "docker-ruff",
                "docker-mypy",
            )
        ]
        return VerificationReport(
            task_id=task_id,
            status=ReportStatus.FAILED if failed else ReportStatus.VERIFIED,
            summary="Mocked deterministic verification result.",
            checks=checks,
            docker_available=True,
            image_available=True,
        )

    monkeypatch.setattr(services.verification_service, "run_verification", verify)
    response = client.post(
        "/api/v1/tasks/execute",
        json={
            "title": "Update source behavior",
            "description": "Update the source value and repair it if verification fails.",
            "repository_path": str(repo_path),
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["task"]["status"] == "VERIFIED"
    assert result["latest_vgro_decision"]["decision"] == "ACCEPT"
    assert len(result["patch_history"]) == 2
    assert len(result["verification_history"]) == 2
    assert result["recovery_attempts"][0]["attempt_type"] == "REPAIR"
    assert result["recovery_attempts"][0]["result"] == "SUCCEEDED"
    assert verification_count == 2
    assert (repo_path / "src.py").read_text(encoding="utf-8") == "value = 1\n"


def test_vgro_evaluation_and_latest_decision_endpoints() -> None:
    import hashlib

    from app.models.task import (
        CheckStatus,
        LifecycleStatus,
        PatchArtifact,
        ReportStatus,
        VerificationCheck,
        VerificationReport,
        WorktreeRecord,
    )

    services = app.state.services
    task = services.task_service.create_task(
        "VGRO API decision",
        "Verify that VGRO exposes a stored decision without host paths.",
        "/private/repositories/vgro-api-test",
    )
    base_sha = "d" * 40
    worktree = WorktreeRecord(
        task_id=task.task_id,
        original_repository_path=task.repository_path,
        worktree_path="/private/worktrees/vgro-api-test",
        base_commit_sha=base_sha,
    )
    services.task_service.store_worktree(task.task_id, worktree)
    services.task_service.update_task(
        task.task_id,
        status=LifecycleStatus.WORKTREE_READY,
        base_commit_sha=base_sha,
        worktree_path=worktree.worktree_path,
    )
    services.task_service.update_task(task.task_id, status=LifecycleStatus.PATCH_GENERATED)
    services.task_service.update_task(task.task_id, status=LifecycleStatus.PATCH_APPLIED)

    diff = "diff --git a/src/api.py b/src/api.py\n"
    patch = PatchArtifact(
        task_id=task.task_id,
        patch_id="patch-vgro-api-test",
        patch_sha256=hashlib.sha256(diff.encode()).hexdigest(),
        patch_size=len(diff.encode()),
        diff=diff,
        changed_files=["src/api.py"],
    )
    services.task_service.store_patch(task.task_id, patch)
    checks = [
        VerificationCheck(
            check_id=check_id,
            check_name=check_name,
            command=[check_id],
            status=CheckStatus.PASS,
            mandatory=True,
            exit_code=0,
        )
        for check_id, check_name in (
            ("changed-paths", "Changed-path validation"),
            ("patch-integrity", "Patch integrity"),
            ("docker-pytest", "pytest verification"),
            ("docker-ruff", "ruff verification"),
            ("docker-mypy", "mypy verification"),
        )
    ]
    report = VerificationReport(
        task_id=task.task_id,
        status=ReportStatus.VERIFIED,
        summary="All required checks passed.",
        checks=checks,
        docker_available=True,
        image_available=True,
    )
    services.task_service.store_verification_report(task.task_id, report)
    services.task_service.update_task(task.task_id, status=LifecycleStatus.VERIFYING)
    services.task_service.update_task(task.task_id, status=LifecycleStatus.VERIFIED)

    response = client.post(f"/api/v1/tasks/{task.task_id}/evaluate")

    assert response.status_code == 200
    decision = response.json()
    assert decision["task_id"] == task.task_id
    assert decision["decision"] == "ACCEPT"
    assert "CORRECTNESS_GATE_PASSED" in decision["reason_codes"]
    assert f"task:{task.task_id}" in decision["evidence_references"]
    assert "/private/" not in response.text

    latest = client.get(f"/api/v1/tasks/{task.task_id}/decision")
    assert latest.status_code == 200
    assert latest.json() == decision
    evidence = client.get(f"/api/v1/tasks/{task.task_id}/evidence")
    assert evidence.status_code == 200
    assert evidence.json()["latest_vgro_decision"] == decision
    assert "/private/" not in evidence.text

    unknown = "task-" + "0" * 32
    assert client.post(f"/api/v1/tasks/{unknown}/evaluate").status_code == 404
    assert client.get(f"/api/v1/tasks/{unknown}/decision").status_code == 404
