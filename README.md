# ASEP

Autonomous Software Engineer Platform (ASEP) is a Python-based engineering platform that accepts software issues, inspects repositories, proposes implementation plans, and records verification evidence without running untrusted repository code on the host.

## Milestones

The project includes isolated patch generation, Docker-only verification, durable
execution evidence, bounded VGRO-authorized recovery, and an optional tools-disabled
Copilot task-generation provider. Deployment remains out of scope.

### Milestone 1 complete

- FastAPI application startup and health checks
- Issue intake validation with Pydantic
- Local Git repository inspection with path validation
- Deterministic mock AI planning for repository-specific implementation work
- API-oriented foundation for future patch generation and verification

### Milestone 2 foundation

- Isolated Git worktrees for engineering tasks
- Isolated, validated structured patch proposals
- Task-scoped in-memory evidence storage
- Docker-only repository verification (no host fallback)
- Structured check/report statuses and evidence retrieval

### Milestone 3.0: VGRO decision engine

- Deterministic, infrastructure-independent decisions from task, patch, worktree, and verification evidence
- Hard rejection of invalid patch hashes, failed integrity checks, security failures, and prohibited paths
- Human review for missing, skipped, blocked, inconclusive, or misassociated evidence
- Bounded retry and repair recommendations; an in-memory tracker records attempts but does not execute them
- Optimization eligibility only after all mandatory correctness checks pass

### Milestone 4.4: task-generation provider foundation

- Separate task-generation and issue-planning interfaces
- Safe `unavailable` production default; no generated placeholder patches
- Explicit fixture-only mock proposals that fail closed on unmapped tasks
- Optional Copilot SDK provider with strict structured proposals and tool-disabled sessions
- Bounded repository context with sensitive-path exclusions and secret redaction
- Provider status and safe execution metadata in task/evidence APIs

### Milestones 4.5-4.6: durable task execution

- SQLAlchemy persistence for tasks, worktrees, patch and verification histories,
  provider attempts, execution stages, recovery attempts, and VGRO decisions
- Additive schema migrations with SQLite default and configurable PostgreSQL URLs
- `POST /api/v1/tasks/execute` runs generation, isolated patch application, mandatory
  Docker verification, VGRO evaluation, and only explicitly authorized recovery
- Recovery uses the configured proposal provider and sends bounded check names and
  classifications, never raw verifier output; all recovery attempts are reverified

### Milestone 5.0 foundation

- Dark responsive React/TypeScript dashboard for overview, task submission/history,
  task evidence and diff, repository inspection, VGRO decisions, and backend settings
- Database readiness and integration status endpoints, persisted execution metrics,
  request IDs, optional bearer-token protection, and process-local API rate limiting
- False decision rates are explicitly unavailable until tasks have independent ground-truth labels

## Architecture overview

The project is organized into five conceptual layers:

- API layer: request validation, serialization, and routing
- Service layer: issue management and orchestration logic
- Repository layer: Git repository discovery and static analysis
- Agent layer: provider abstraction and implementation planning
- Model layer: typed request/response contracts

## Local setup

1. Create a virtual environment.
2. Install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

3. Copy the example environment file and adjust paths if needed:

```bash
cp .env.example .env
```

## Running the service

```bash
uvicorn app.main:app --reload
```

The service uses the `unavailable` task-generation provider by default. Planning remains
deterministic and separate from patch generation. Tasks and evidence are stored in a
local SQLite database at `~/.local/share/asep/asep.sqlite3` by default; set
`ASEP_DATABASE_URL` to use another SQLAlchemy-supported database such as PostgreSQL.
Set `ASEP_ALLOWED_REPO_ROOTS` to comma-separated repository roots before startup if
the default roots do not include your repositories.

Run the dashboard in another terminal with Node.js 20+:

```bash
npm --prefix frontend ci
npm --prefix frontend run dev
```

The Vite development server proxies API calls to `http://127.0.0.1:8000`. Configure
`VITE_API_BASE_URL` when the API is hosted elsewhere.

## Task-generation providers

Configure task generation with:

```dotenv
ASEP_TASK_PROVIDER=unavailable
ASEP_TASK_MODEL=auto
ASEP_TASK_TIMEOUT_SECONDS=60
```

`unavailable` is the safe default and always fails closed. `mock` is only for explicit
demonstrations; its production configuration has no proposal fixtures, so unmapped
tasks fail closed. Deterministic tests inject proposals from `tests/fixtures`; the mock
is not a general-purpose code generator.

To opt into the Copilot SDK, install its optional package in the ASEP environment with
`pip install microsoft-copilot-sdk`, authenticate the local Copilot CLI using its
supported local sign-in flow, and set
`ASEP_TASK_PROVIDER=copilot-sdk`. The SDK provider does not become the default and no
Copilot dependency is required to run ASEP. `ASEP_TASK_MODEL` selects the SDK model.
The current integration uses a fresh SDK client per request, bounded by the configured
timeout, and shuts down its session/client after the response. It grants no shell,
filesystem, Git, MCP, plugin, hook, or other host-level tools and only returns a
structured proposal.

The context builder deterministically ranks a small set of relevant files. It excludes
VCS metadata, dependency/vendor/cache/generated directories, secrets and binary files,
caps individual files and total context size, rejects unsafe paths, redacts common
credential patterns, and stores only safe context metadata (including a content hash).
Provider responses are strictly validated and passed to the existing isolated patch
validator; verification and VGRO remain ASEP-owned.

To explicitly run the live provider smoke test, first configure the provider and set
`ASEP_COPILOT_SMOKE_TEST=1` when running the dedicated smoke command documented in
`docs/architecture.md`. This is a real Copilot request and may consume usage. It is
never run by the automated test suite.

## Docker verification image

Verification will not run pytest, Ruff, or mypy on the host. Build the required image
before requesting verification:

```bash
docker build --file Dockerfile.verification --tag asep-verification:0.1.0 .
```

The image uses a digest-pinned Python release, pinned Python requirements, and a
pinned Debian package snapshot for Git. The task-worktree bind mount is privately
SELinux-relabelled (`:Z`) for Fedora. If Docker or this exact image is unavailable, the
report is `BLOCKED`; ASEP does not pull another image or fall back to host execution.

## Validation

Unit tests (Docker interactions are mocked except for explicit integration tests):

```bash
pytest -q
ruff check .
mypy app
```

The deterministic task-generation/provider suite can also be run directly with
`pytest -q tests/test_task_generation.py tests/test_worktree_patch.py`. Its proposals
and SDK replies are local fixtures; it sends no Copilot requests.

Disposable mock-provider pilot repositories cover bug fixes, small features, test
corrections, regression rejection, and invalid proposals:

```bash
pytest -q tests/pilots
```

These are deterministic mocked execution results, not live Copilot or Docker pilot
results. The real Docker sandbox integration tests remain separate.

Actual Docker integration tests require the built image and a working daemon:

```bash
pytest -q tests/integration/test_docker_sandbox.py
```

These are real Docker calls, not mocks. They skip if the daemon or image is missing.

## API endpoints

- `GET /health`
- `GET /ready`
- `GET /api/v1/system/status`
- `GET /api/v1/metrics`
- `POST /api/v1/issues`
- `POST /api/v1/repositories/inspect`
- `POST /api/v1/agent/plan`
- `POST /api/v1/agent/patch`
- `POST /api/v1/tasks/execute`
- `GET /api/v1/tasks`
- `GET /api/v1/task-generation/status`
- `POST /api/v1/verification/run`
- `POST /api/v1/tasks/{task_id}/evaluate`
- `GET /api/v1/tasks/{task_id}/decision`
- `GET /api/v1/tasks/{task_id}`
- `GET /api/v1/tasks/{task_id}/evidence`

## Example issue request

```json
{
  "title": "Fix login validation",
  "description": "The login form accepts empty usernames. Add a guard for blank input and a regression test.",
  "tags": ["bug", "auth"]
}
```

## Example repository inspection request

```json
{
  "repository_path": "/tmp/example-project"
}
```

## Example planning request

```json
{
  "title": "Fix login validation",
  "description": "The login form accepts empty usernames. Add a guard for blank input and a regression test.",
  "repository_path": "/tmp/example-project"
}
```

## Notes

- Repository test/lint/type-check code runs only inside the restricted Docker sandbox.
- Git metadata commands run on the host; arbitrary repository code does not.
- Worktree creation rejects dirty repositories. The original working tree is not patched.
- Worktree population avoids repository checkout hooks and Git filters on the host.
- Verification results use `PASS`, `FAIL`, `ERROR`, and `SKIPPED` check statuses, with
  `VERIFIED`, `FAILED`, `INCOMPLETE`, or `BLOCKED` report statuses. Skipped checks
  cannot produce `VERIFIED`.
- VGRO consumes structured stored evidence, not an agent's self-assessment. Its default
  policy requires changed-path validation, patch-integrity, pytest, Ruff, and mypy;
  prohibits common secret paths; allows at most one explicitly classified retry and
  one repair; and leaves optimization disabled.
- `ACCEPT` means the evidence passed VGRO's correctness gate. It is not approval to
  merge or deploy. Production deployment remains human-gated and is not implemented.
- The execution endpoint performs `RETRY` or `REPAIR` only when VGRO explicitly permits
  it and budget remains. Unclassified failures require human review.
- Task, provider, patch, verification, recovery, and decision evidence survives service
  restarts. The latest patch/report are available alongside their persisted histories.
- The planning mock is deterministic. Task-generation mocks only return explicitly
  mapped proposals and are not general-purpose code generators.
- Copilot SDK integration is optional and has not been validated with a live request.
- Set `ASEP_API_TOKEN` to a random secret of at least 32 characters to require bearer
  authentication for API routes; health/readiness endpoints stay public. API rate
  limiting is process-local and is not a substitute for an edge proxy in multi-worker
  deployments.
- The dashboard is a functional first control-plane view, not the complete dashboard
  requested by the 5.0 specification. Repository administration, experiments, charts,
  cancellation, and live stage streaming are not implemented.
- `npm --prefix frontend run build` type-checks and builds the dashboard.
- Production deployment, Compose orchestration, staging approval, rollback, and
  deployment history are not implemented. Do not treat this repository as production
  ready.
- No commit, merge, push, or deployment is performed by ASEP itself. Real Copilot requests remain
  opt-in and were not used for automated validation.

## ASEP 5.0 readiness

| Area | Status |
| --- | --- |
| AI provider and isolated task execution | PARTIAL |
| Durable SQLite persistence and recovery evidence | COMPLETE |
| PostgreSQL deployment and integration validation | NOT VALIDATED |
| Dashboard core execution views | PARTIAL |
| API auth, request IDs, and rate limiting | PARTIAL |
| Metrics with labeled decision ground truth | NOT IMPLEMENTED |
| Deployment lifecycle, approval, and rollback | NOT IMPLEMENTED |
| Production readiness | NOT READY |
