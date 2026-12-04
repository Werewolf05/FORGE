# ASEP architecture

## Milestones 2.1, 3.0, 3.1, and 3.2 scope

The implementation supports issue intake, repository inspection, isolated patch creation,
evidence-backed verification, deterministic VGRO decisions, durable SQLite evidence,
experiment record lifecycle management, and bounded VGRO-authorized retries/repairs.
It does not run benchmarks or deploy.

## Components

- **API:** Pydantic request/response models and thin FastAPI routes. An `AppServices` container is created at application startup and supplied through request dependencies.
- **Task/evidence store:** SQLAlchemy repositories keyed by UUID-based task IDs. Task and current worktree state are stored with append-only patch, verification-report/check, and decision histories. Each service operation owns and closes a transaction-scoped session.
- **Database/migrations:** SQLite is configured through `ASEP_DATABASE_URL` (default `sqlite:///./asep.db`). PostgreSQL is supported with `psycopg`; fresh PostgreSQL databases initialize from the SQLAlchemy schema. Foreign keys are enabled on every SQLite connection. Ordered scripts in `migrations/` are tracked in `schema_migrations`; the runner recognizes the previous unversioned SQLite schema as v1 and upgrades it without discarding evidence.
- **Worktree manager:** Rejects dirty source repositories, records the main repository and base SHA, and creates a detached per-task worktree under a private managed root. It registers worktrees without checkout and materializes Git objects without hooks or filters. Cleanup only removes a registered, clean worktree identified by its stored record; it never uses force removal.
- **Patch engine:** Obtains a structured proposal from the mock provider; validates the entire proposal; uses directory file descriptors and no-follow opens for patch writes; and records the complete Git diff, changed paths, file hashes, and patch hash.
- **Verification engine:** Collects Git integrity and path evidence, then invokes pytest, Ruff, and mypy only through the configured Docker sandbox service. Git metadata commands run on the host; repository test/lint/type-check code does not.
- **Docker sandbox:** Uses a locally built, digest-pinned verification image, network isolation, a read-only container root, a read/write mount of only the task worktree, Fedora SELinux relabeling, non-root UID, resource caps, timeouts, output capture, and forced container cleanup.
- **VGRO domain:** `app/vgro/decision_engine.py` evaluates typed task, worktree, patch, verification, policy-violation, and recovery-attempt evidence. It has no FastAPI, Docker, Git, or AI-provider dependency. The API supplies evidence from the task-scoped store and persists the resulting decision.
- **Recovery budget store:** Retry/repair attempts and per-task budgets are persisted. A single transaction atomically consumes one budget unit and adds the associated attempt; database checks, per-decision authorization uniqueness, and `(task_id, attempt_number)` uniqueness prevent duplicate reservations or negative budgets.
- **Recovery orchestrator:** Reads the latest persisted decision, checks its fingerprint against current evidence, verifies explicit failure classifications, and atomically reserves a decision-linked attempt. Only `RETRY` or `REPAIR` can proceed. It re-verifies in Docker, persists new reports, reevaluates VGRO, and continues only while the next persisted decision and budget authorize it.
- **Repair interface:** An optional provider receives a typed task summary, repository inventory, and structured failed-check evidence (no absolute paths or raw Docker output) and returns a structured proposal. The existing patch engine validates and applies it only inside the managed worktree, creates a new immutable patch ID/hash, and requires complete Docker verification. No provider is configured by default; repair attempts then end as `BLOCKED`.
- **Repair provider registry:** `app/agent/repair_providers.py` exposes an explicit deterministic
  mock provider and an unavailable provider. Responses are normalized into typed proposal,
  refusal, unavailable, or malformed states before the patch service sees them. It also exposes
  the optional official Copilot SDK adapter, which uses empty mode and a deny-all permission
  handler; no private Copilot interface is used.
- **Task-generation provider:** `app/agent/task_generation.py` defines a separate typed provider
  contract for repository-grounded proposals. The context builder deterministically selects
  bounded text files from the inspected repository while excluding sensitive paths, symlinks,
  binary files, and common generated/vendor directories; it redacts common credential patterns.
  The unavailable provider is the default. Tests inject explicit mock proposals; a generic mock
  response is never synthesized for arbitrary tasks. The optional Copilot SDK adapter reuses the
  restricted repair-provider lifecycle and cannot access tools or apply changes.
- **Task execution service:** `app/services/execution_service.py` coordinates repository
  inspection, bounded context generation, proposal validation, managed-worktree patching,
  Docker-only verification, evidence persistence, VGRO evaluation, and authorized recovery. The
  provider does not own execution or decision authority. Provider outcomes are stored as safe
  task metadata; prompts, raw model output, and repository snippets are not persisted.
- **Experiments:** Experiment IDs, task association, status transitions, metadata, fingerprints, and timestamps are persisted separately from decisions. Creating an experiment does not run benchmarks or optimization workloads.
- **Research evaluation:** `app/research` runs a versioned structured-evidence benchmark and
  exports JSON/CSV reports. It is isolated from production recovery services; unsafe baselines
  and ablations are simulation-only.

## VGRO decision flow

```mermaid
flowchart TD
    A[Task-scoped structured evidence] --> B{Security, prohibited path, or invalid patch?}
    B -- Yes --> R[REJECT]
    B -- No --> C{Evidence complete and references consistent?}
    C -- No --> H[HUMAN_REVIEW]
    C -- Yes --> D{Docker, image, and mandatory checks actually passed?}
    D -- No / skipped / inconclusive --> H
    D -- Explicit transient failure --> E{Retry budget remains?}
    E -- Yes --> T[RETRY recommendation]
    E -- No --> H
    D -- Explicit recoverable correctness failure --> F{Repair budget remains?}
    F -- Yes --> P[REPAIR recommendation]
    F -- No --> H
    D -- Verified correctness gate --> G{Optimization enabled by policy?}
    G -- Yes --> O[OPTIMIZE eligible]
    G -- No --> Q[ACCEPT]
```

Decisions are deterministic for identical evidence, policy, and attempt history. The
decision result includes policy version, machine-readable reason codes, explanatory
reasons, stable evidence references, remaining budgets, and whether an attempt or
human approval is permitted/required.

The evaluation fingerprint is SHA-256 over canonical sorted-key JSON of stable task
state, patch version and hashes, verification status/check evidence, policy, recovery
history, and remaining budgets. Timestamps are excluded. Decision IDs, creation
timestamps, and fingerprints are retained for every evaluation; listing decision history
orders by creation time and ID.

## Persistent schema and lifecycle

The versioned schema includes `tasks`, `worktrees`, `patches`, `verification_reports`,
`verification_checks`, `vgro_decisions`, `recovery_attempts`, `task_budgets`, and
`experiments`. Patches have a per-task version; verification reports have a per-task
sequence and retain their checks. VGRO decisions and evidence history are appended, not
replaced. Migration 004 adds recovery audit fields and task-scoped foreign-key references;
legacy unexecuted `STARTED` reservations are recorded as `ABORTED`. The `/evidence`
endpoint remains a latest-evidence view.

Run migrations explicitly with `python -m app.db.migrate`; application initialization
also applies pending migrations. Set `ASEP_DATABASE_URL` to a SQLite SQLAlchemy URL to
choose a different file. The migration runner is SQLite-only in this milestone; a
PostgreSQL backend is not implemented.

History endpoints are paginated with a maximum of 100 rows per request. Verification-history
API responses include check status summaries but omit raw stdout/stderr and command
details. Full verification evidence remains in the local database, which must be
protected as sensitive data.

`GET /api/v1/tasks/{task_id}/recovery` returns task-scoped budgets and attempt history.
`POST /api/v1/tasks/{task_id}/recovery/execute` starts an authorized bounded chain; the
legacy `POST /api/v1/tasks/{task_id}/recovery-attempts` path is retained as an execution
alias and cannot directly create a reservation. Responses omit filesystem paths, Docker
output, and raw provider details. Experiment endpoints still manage records only and do
not run benchmarks or optimization.

## Default VGRO policy

The versioned `VGROPolicy` defaults to one retry and one repair attempt, optimization
disabled, and the mandatory check IDs `changed-paths`, `patch-integrity`,
`docker-pytest`, `docker-ruff`, and `docker-mypy`. Common environment files, secret
directories, private keys, and PEM files are prohibited. Mandatory security failures
are hard rejections. Missing or inconclusive evidence, unavailable Docker/image,
skipped checks, and unknown failure classifications require human review.

Failure checks are recoverable or transient only when their structured
`failure_classification` explicitly says so. The verifier defaults this field to
`UNKNOWN`; ordinary test failures are therefore not automatically repairable. The
optional repair provider protocol has no configured production or paid implementation.

## Decision meanings

- `ACCEPT`: all evidence and mandatory correctness checks passed. This is not a merge,
  release, or production-deployment approval.
- `OPTIMIZE`: the correctness gate passed and policy explicitly enabled optimization.
  Candidate benchmarking is performed by `OptimizationService` only in Docker. It requires a
  verified candidate report, parses structured benchmark output, and accepts only configured
  speed and memory thresholds.
- **Observability:** Optional OpenTelemetry spans cover task execution and optimization. Telemetry
  is disabled by default and cannot change task safety or decision outcomes.
- `REPAIR`: evidence explicitly classified a failed correctness check as recoverable
  and repair budget remains.
- `RETRY`: evidence explicitly classified a failure as transient infrastructure and
  retry budget remains.
- `REJECT`: patch integrity, path, or security policy evidence requires a hard stop.
- `HUMAN_REVIEW`: evidence is missing, ambiguous, blocked, skipped, inconsistent, or
  has exhausted the applicable budget.

## Bounded recovery lifecycle

`POST /api/v1/tasks/{task_id}/recovery/execute` accepts an optional requested action. The
request does not authorize anything: the orchestrator fetches the latest persisted VGRO
decision, requires its task and policy to match, and recomputes the evaluation fingerprint
from current evidence and budgets before reserving an attempt. A decision can authorize
only one attempt. SQLite budget decrement and `STARTED` row creation are one transaction;
an active-attempt uniqueness constraint and the per-task count cap prevent concurrent
double execution.

Retries run the complete verification suite through the Docker sandbox only. VGRO can
recommend a retry only for explicitly classified transient infrastructure failures;
verification errors, unknown failures, test failures without classification, security
failures, or missing Docker evidence stop or block recovery. Docker startup errors receive
the transient classification only for a conservative allowlist of known transport/runtime
messages.

Repair proposals are never applied to the original repository. The patch engine applies
them inside the task worktree after path, extension, size, symlink, and sensitive-file
checks; every candidate is stored as a new patch history record and verified in Docker.
The attempt is then completed, the new verification evidence is persisted, and VGRO is
reevaluated and persisted. This ordering makes the outcome part of the next fingerprint.
The follow-up decision ID is linked to the attempt after persistence.

Each recovery chain is limited by `VGROPolicy.max_retry_attempts`,
`VGROPolicy.max_repair_attempts`, `ASEP_MAX_RECOVERY_ATTEMPTS` (default 2 per task), and
`ASEP_RECOVERY_TIMEOUT_SECONDS` (default 300 seconds, maximum 1800). Attempts interrupted
for longer than the configured timeout plus a 60-second grace period are marked `ABORTED`
on startup. The database retains the start/end times, reserved budgets, authorizing and
subsequent decision IDs, original/result patch IDs, verification report ID, outcome,
failure reason, and correlation ID.

## Verification state

Individual mandatory checks report `PASS`, `FAIL`, `ERROR`, or `SKIPPED`. The overall report is:

- `VERIFIED`: every mandatory check ran and passed.
- `FAILED`: an executed mandatory check failed.
- `INCOMPLETE`: mandatory evidence had an execution error or was skipped.
- `BLOCKED`: Docker or the required local verification image was unavailable.

No skipped or inconclusive check can make a task verified.

## API task lifecycle

`CREATED -> WORKTREE_READY -> PATCH_GENERATED -> PATCH_APPLIED -> VERIFYING -> VERIFIED|FAILED|INCOMPLETE|BLOCKED`

Authorized recovery transitions a failed task through `VERIFYING` for retry, or through
`PATCH_APPLIED -> VERIFYING` for repair. Every verification result updates task state
before VGRO reevaluation. A new task patch version is an immutable evidence record; its
actual worktree diff is rehashed before verification.

Patch proposal errors produce `REJECTED` or `FAILED`, never a successful task status. Responses omit absolute repository/worktree paths. Task evidence includes the worktree base SHA and repository name without exposing the host directory.

## Known limitations

- The mock provider emits deterministic demonstration proposals; it is not repository-aware code synthesis.
- Verification results depend on the exact locally built image tag. ASEP will not pull or substitute an image when it is missing.
- Docker daemon access remains a host trust boundary. The platform controls container restrictions but cannot contain a compromised Docker daemon or host kernel.
- SQLite is suitable for the current single-host/laptop milestone. PostgreSQL,
  multi-host coordination, and encryption-at-rest are not implemented.
- Recovery decisions are recommendations only. Retry/repair execution, benchmark
  collection, and optimization are not implemented.
- No patch commits, merges, push, release, or automatic deployment are implemented.
