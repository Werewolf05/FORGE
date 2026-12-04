# ASEP

Autonomous Software Engineer Platform (ASEP) is a Python-based engineering platform that accepts software issues, inspects repositories, proposes implementation plans, and records verification evidence without running untrusted repository code on the host.

## Milestones

The project has implemented Milestones 2.1, 3.0, 3.1, and 3.2: Docker-gated verification,
deterministic VGRO decisions, durable evidence, and bounded VGRO-authorized recovery.
Optimization workloads and deployment remain out of scope.

### Milestone 1 complete

- FastAPI application startup and health checks
- Issue intake validation with Pydantic
- Local Git repository inspection with path validation
- Deterministic mock AI planning for repository-specific implementation work
- API-oriented foundation for future patch generation and verification

### Milestone 2 foundation

- Isolated Git worktrees for engineering tasks
- Deterministic mock patch proposals
- Task-scoped SQLite evidence storage (completed in Milestone 3.1)
- Docker-only repository verification (no host fallback)
- Structured check/report statuses and evidence retrieval

### Milestone 3.0: VGRO decision engine

- Deterministic, infrastructure-independent decisions from task, patch, worktree, and verification evidence
- Hard rejection of invalid patch hashes, failed integrity checks, security failures, and prohibited paths
- Human review for missing, skipped, blocked, inconclusive, or misassociated evidence
- Bounded retry and repair recommendations; attempt recording is durable in Milestone 3.1 and never executes them
- Optimization eligibility only after all mandatory correctness checks pass

### Milestone 3.1: persistence and experiment foundation

- SQLite + SQLAlchemy repositories, foreign-key enforcement, and versioned SQL migrations
- Durable tasks, worktrees, append-only patch/report/decision histories, and check evidence
- Transactional retry/repair budget updates with unique per-task attempt numbering
- Timestamp-independent canonical SHA-256 evaluation fingerprints
- Persistent experiment records and explicit lifecycle transitions; no optimization work runs

### Milestone 3.2: bounded recovery execution

- Retry and repair execution requires the latest persisted VGRO decision and matching evidence fingerprint.
- Recovery reservations atomically record the decision authorization and decrement persistent budgets.
- Retries rerun the complete verification suite only through the existing Docker sandbox.
- Repairs use an optional structured proposal provider and the existing validated managed-worktree patch engine.
- Every attempt records terminal outcomes, verification and subsequent decision IDs, and a correlation ID.
- VGRO is reevaluated after each completed action; execution stops on blocking decisions or configured limits.
- No repair provider is configured by default; authorized repairs are recorded as `BLOCKED`.
- No merge, push, production deployment, or optimization workload is performed.

### Milestone 3.3: repair provider integration

- Typed proposal-only repair requests and responses are normalized before patch application.
- The provider registry supports the deterministic `mock` provider for tests and an explicit
  `unavailable` provider (the default); no external or Copilot-private API is assumed.
- Provider refusal, timeout, unavailable, and malformed responses fail closed and remain in the
  durable recovery audit; providers cannot write files, run commands, or authorize VGRO.
- Configure `ASEP_REPAIR_PROVIDER=mock` only for local/test demonstrations. External provider
  credentials and raw repository secrets are not accepted or forwarded.

### Milestone 4.4: repository-grounded task generation

- Initial task generation is a separate proposal-only provider interface. The default is
  `ASEP_TASK_PROVIDER=unavailable`; no patch is fabricated when a provider is missing.
- `ASEP_TASK_PROVIDER=copilot_sdk` enables the optional official SDK adapter (install
  `pip install -e '.[copilot]'`). It shares the repair provider's restricted SDK lifecycle and
  proposes structured changes only; ASEP validates and applies them in its managed worktree.
- Context is selected deterministically from the inspected repository, excludes sensitive,
  generated, vendor, and symlinked content, redacts common credential patterns, and is bounded by
  `ASEP_TASK_CONTEXT_FILE_BYTES` and `ASEP_TASK_CONTEXT_TOTAL_BYTES`. `ASEP_TASK_TIMEOUT_SECONDS`
  bounds each provider request. Provider responses, prompts, and raw repository snippets are not
  persisted.
- `MockTaskGenerationProvider` is for deterministic tests with an explicitly supplied fixture;
  enabling the provider name alone does not provide generic or title-based patches. Use
  `GET /api/v1/task-generation/provider` to inspect configured availability.
- A live Copilot smoke test exists but is opt-in. It was not run as part of normal validation:

  ```bash
  ASEP_ALLOW_LIVE_COPILOT_SMOKE_TEST=true python -m app.agent.copilot_smoke_test
  ```

### Milestone 3.4: official Copilot SDK provider

- `ASEP_REPAIR_PROVIDER=copilot_sdk` enables the optional `github-copilot-sdk` adapter.
- The adapter uses the locally authenticated Copilot CLI, `model=auto`, SDK empty mode, no
  tools/MCP/plugins/skills, and a deny-all permission handler.
- Only bounded, redacted source snippets and structured verification summaries are sent to
  Copilot. The provider proposes JSON changes but cannot read/write files, run commands, or
  authorize recovery.
- Install the optional dependency with `pip install -e '.[copilot]'`. If the SDK, runtime,
  authentication, entitlement, or rate limit is unavailable, recovery is durably `BLOCKED`.
  ASEP does not silently fall back to another provider.

### Milestone 3.5: reproducible VGRO evaluation

- The deterministic benchmark dataset contains correctness, integrity, security, evidence,
  infrastructure, recovery, and budget-exhaustion cases.
- Baseline A (no recovery), controlled simulation Baseline B (recovery without VGRO), and the
  proposed VGRO-gated system are reported with explicit metric definitions.
- JSON and CSV reports exclude generated identifiers from reproducibility comparisons; timestamps
  are presentation metadata only. Ablations are benchmark-only and never alter production policy.

Run the benchmark:

```bash
python -m app.research.benchmark --json /tmp/vgro-report.json --csv /tmp/vgro-outcomes.csv
```

Add `--database sqlite:///./asep.db` to persist the report as a completed experiment record
through the existing SQLAlchemy experiment layer.

The real provider is never used by benchmark tests. Run its opt-in smoke test separately:

```bash
ASEP_REPAIR_PROVIDER=copilot_sdk python -m app.research.copilot_smoke
```

### Milestone 4.0: end-to-end demonstration

Run a disposable demonstration of a successful task and a bounded mock-provider recovery:

```bash
python -m app.demo
```

The command creates temporary Git repositories and SQLite evidence, applies patches only in
managed worktrees, runs the existing Docker-only verification service, and prints scenario
decisions, verification counts, recovery attempts, provider identity, and final outcomes as JSON.
It never uses the live Copilot provider and never modifies this repository or another user project.
If Docker or the `asep-verification:0.1.0` image is unavailable, the scenarios are reported as
blocked; the demo does not fall back to host execution or fabricate verification success.

Research methodology, baseline definitions, metrics, limitations, and threat considerations are
documented in [docs/research_methodology.md](docs/research_methodology.md).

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

3. Copy the example environment file and adjust paths/database URL if needed:

```bash
cp .env.example .env
```

## Running the service

```bash
uvicorn app.main:app --reload
```

### Running the web dashboard

Start the FastAPI backend and React dashboard in separate terminals:

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. Set `VITE_ASEP_API_URL` to a different backend URL when needed; the dashboard sends task submissions only through the existing backend execution API.

The service uses the deterministic mock provider; engineering tasks and evidence persist
in SQLite by default at `./asep.db`.
Set `ASEP_ALLOWED_REPO_ROOTS` to comma-separated repository roots before startup if
the default roots do not include your repositories.

Set `ASEP_DATABASE_URL`, for example `sqlite:////var/lib/asep/asep.db`, to choose another
database file. PostgreSQL is also supported with the optional driver:

```bash
pip install -e '.[postgres]'
export ASEP_DATABASE_URL=postgresql+psycopg://asep:change-me@localhost:5432/asep
```

SQLite remains the default. PostgreSQL initialization uses the current SQLAlchemy schema and
records schema version 8; existing SQLite migration history is preserved. Database-backed
execution leases record claims, heartbeats, expiry, terminal outcomes, and abandoned attempts.
The persistent pull queue schedules tasks by priority, gates dependencies, applies global and
per-repository concurrency limits, tracks worker heartbeats, and fences cancelled work. Workers
poll `POST /api/v1/queue/run-next` with a stable worker ID; the request claims and executes one
eligible task synchronously. Configure `ASEP_QUEUE_MAX_CONCURRENCY` and
`ASEP_QUEUE_MAX_PER_REPOSITORY`. Expired tasks that have not started side effects are retried
with bounded exponential cooldowns using `ASEP_QUEUE_MAX_CRASH_RETRIES`; failures after work
starts are not blindly retried and remain subject to VGRO. Queue API access is scoped to the
authenticated task owner.
In production, all API routes require a bearer token. Configure `ASEP_AUTH_TOKENS` as a JSON
mapping of unique user IDs to unique tokens of at least 32 characters. Production startup fails
closed when the token map is missing. Tasks and task evidence are scoped to their creating user.
`ASEP_MAX_RECOVERY_ATTEMPTS` caps attempts per task (default `2`) and
`ASEP_RECOVERY_TIMEOUT_SECONDS` bounds each recovery chain (default `300`, maximum `1800`).
Schema migrations run at application initialization; to run them explicitly:

```bash
python -m app.db.migrate
```

The migration runner currently supports SQLite URLs. It preserves prior schema data while
upgrading evidence histories, recovery execution audit fields, execution leases, and task ownership.
`ASEP_REPAIR_PROVIDER` defaults to `unavailable`; supported values are `mock` and
`copilot_sdk`. `ASEP_REPAIR_MODEL` defaults to `auto`. Context limits are controlled by
`ASEP_REPAIR_CONTEXT_FILE_BYTES` and `ASEP_REPAIR_CONTEXT_TOTAL_BYTES`.
Task generation is independently configured with `ASEP_TASK_PROVIDER` (default
`unavailable`; optional `copilot_sdk`), `ASEP_TASK_MODEL`, `ASEP_TASK_TIMEOUT_SECONDS`,
`ASEP_TASK_CONTEXT_FILE_BYTES`, and `ASEP_TASK_CONTEXT_TOTAL_BYTES`. The API endpoint
`GET /api/v1/task-generation/provider` and the New Task/Settings dashboard views show current
provider availability; an unavailable provider prevents task execution rather than producing a
placeholder patch.
Optimization authorization is disabled by default. Set `ASEP_OPTIMIZATION_ENABLED=true` only
when the VGRO policy should permit benchmark-gated optimization.
OpenTelemetry is optional and disabled by default. Install `asep[observability]`, then enable
it with `ASEP_TELEMETRY_ENABLED=true`; set `ASEP_TELEMETRY_ENDPOINT` for an OTLP HTTP exporter.
If the optional packages are absent, ASEP continues without telemetry.

### Executing a complete software task

Submit a repository task to the single pipeline endpoint after starting the service:

```bash
curl -sS -X POST http://127.0.0.1:8000/api/v1/tasks/execute \
  -H 'content-type: application/json' \
  -d '{
    "title": "Fix invalid email acceptance",
    "description": "Reject invalid email addresses during registration and preserve valid registrations.",
    "repository_path": "/absolute/path/to/clean/git/repository"
  }'
```

The response includes the task status, bounded implementation plan, changed files and patch
identity, Docker verification checks, the persisted VGRO decision, recovery attempts, and the
final outcome. The original repository must be clean and is never modified; all changes are
applied in an ASEP-managed worktree. If the configured generation provider is unavailable, the
request fails closed. Docker verification remains mandatory and never falls back to host
execution. The default generation provider is unavailable; deterministic generation fixtures are
injected by tests only. Live Copilot task generation is optional and is never invoked by ordinary
tests.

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

## Local Docker deployment

The Compose stack builds the backend and dashboard, starts PostgreSQL with persistent storage,
runs schema initialization before the API, and waits for database/application health checks.
Only the dashboard is published, bound to loopback on port 8080. Repository mounts must be
prepared explicitly. The database and application evidence are in named volumes.

Create private secret files (the directory is ignored by Git). Compose mounts them read-only
and uses Docker's private SELinux relabel (`:Z`) for hosts with SELinux enforcing. The dashboard
token is printed once so it can be entered in Settings:

```bash
install -d -m 700 secrets
openssl rand -hex 32 > secrets/postgres_password
TOKEN="$(openssl rand -hex 32)"
printf '{"operator":"%s"}\n' "$TOKEN" > secrets/api_tokens.json
printf 'postgresql+psycopg://asep:%s@db:5432/asep\n' \
  "$(cat secrets/postgres_password)" > secrets/database_url
chmod 644 secrets/*
printf 'Dashboard bearer token: %s\n' "$TOKEN"
unset TOKEN
```

Generate random values with `openssl rand -hex 32`, then start and check the application:

```bash
mkdir -p repositories
docker compose config
docker compose up --build -d
curl --fail http://127.0.0.1:8080/readyz
```

Open `http://127.0.0.1:8080` and enter the bearer token in Settings. `docker compose down`
preserves both named volumes. Do not use `docker compose down -v` on data you want to keep.
The Compose deployment intentionally does not mount the host Docker socket or grant the API
container Docker-daemon privileges. Consequently, Docker verification is blocked in this stack
until an independently isolated verifier is configured; verification never falls back to host
execution. This stack is not production-ready until that verifier and repository authorization
are configured and validated.

## Validation

Unit tests (Docker interactions are mocked except for explicit integration tests):

```bash
pytest -q
ruff check .
mypy app
```

Actual Docker integration tests require the built image and a working daemon:

```bash
pytest -q tests/integration/test_docker_sandbox.py
```

These are real Docker calls, not mocks. They skip if the daemon or image is missing.

## API endpoints

- `GET /health`
- `GET /readyz`
- `POST /api/v1/issues`
- `POST /api/v1/repositories/inspect`
- `POST /api/v1/agent/plan`
- `POST /api/v1/agent/patch`
- `POST /api/v1/tasks/execute`
- `POST /api/v1/tasks/{task_id}/optimize`
- `POST /api/v1/verification/run`
- `POST /api/v1/tasks/{task_id}/evaluate`
- `GET /api/v1/tasks/{task_id}/decision`
- `GET /api/v1/tasks/{task_id}`
- `GET /api/v1/tasks/{task_id}/evidence`
- `GET /api/v1/tasks/{task_id}/executions`
- `POST /api/v1/tasks/queue`
- `GET /api/v1/queue`
- `POST /api/v1/queue/run-next`
- `GET /api/v1/workers`
- `POST /api/v1/tasks/{task_id}/cancel`
- `GET /api/v1/tasks/{task_id}/patches`
- `GET /api/v1/tasks/{task_id}/verification-history`
- `GET /api/v1/tasks/{task_id}/decisions`
- `GET /api/v1/tasks/{task_id}/recovery`
- `POST /api/v1/tasks/{task_id}/recovery/execute`
- `POST /api/v1/tasks/{task_id}/recovery-attempts`
- `POST /api/v1/tasks/{task_id}/experiments`
- `GET /api/v1/tasks/{task_id}/experiments`
- `GET /api/v1/tasks/{task_id}/experiments/{experiment_id}`
- `PATCH /api/v1/tasks/{task_id}/experiments/{experiment_id}`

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
- `RETRY` and `REPAIR` are executable only through the recovery orchestrator and only
  when the latest persisted VGRO decision, evidence fingerprint, and remaining budget agree.
  Transient failures must be explicitly classified; ordinary test failures are not retried.
- Repairs require a configured `RepairProvider`. It returns only a structured candidate
  proposal; ASEP validates and applies that proposal in the managed task worktree, then
  runs the full Docker verification suite and persists a new VGRO decision. Without a
  provider, the attempt is persisted as `BLOCKED`.
- Recovery chains are bounded by persistent retry/repair budgets, the per-task attempt
  cap, and the wall-clock setting. An interrupted attempt is marked `ABORTED` after its
  configured timeout plus a startup grace period. Recovery never falls back to host
  execution, merges, pushes, or deploys.
- VGRO decisions, patch artifacts, verification reports/checks, recovery attempts/budgets,
  and experiments are durable and task-scoped. Historical evidence is append-only, and
  SQLite writes use transactions with foreign-key enforcement.
- Evaluation fingerprints use canonical JSON + SHA-256 over stable task, patch, verification,
  policy, attempt, and remaining-budget inputs. Timestamp fields are excluded.
- API verification summaries omit raw stdout/stderr and command details; the local database
  retains full verification evidence. Protect the database file as sensitive data.
- Recovery history includes its authorizing decision, budget reservation, patch/report
  references, outcome, and follow-up decision. Recovery attempt execution status is
  updated from `STARTED` to a terminal state; VGRO decisions and patch/report evidence
  remain historical records.
- Experiment endpoints manage records and status only; no benchmark or optimization workloads run.
- The mock provider is intentionally deterministic for development and testing.
- No commit, merge, push, deployment, or autonomous production operation is performed.
