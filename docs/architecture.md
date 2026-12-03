# ASEP architecture

## Milestones 2.1 through 4.6 scope

The implementation supports issue intake, repository inspection, isolated patch creation,
Docker-only verification, durable evidence, deterministic VGRO decisions, and bounded
VGRO-authorized recovery. It does not run benchmarks or deploy.

## Components

- **API:** Pydantic request/response models and thin FastAPI routes. An `AppServices` container is created at application startup and supplied through request dependencies.
- **Task/evidence store:** SQLAlchemy Core persistence keyed by UUID-based task IDs. Additive migrations preserve existing schemas and support SQLite and configured PostgreSQL URLs. Task transitions and their events, applied patch snapshots, verification reports, recovery attempts, and decisions are committed transactionally; histories survive restarts.
- **Worktree manager:** Rejects dirty source repositories, records the main repository and base SHA, and creates a detached per-task worktree under a private managed root. It registers worktrees without checkout and materializes Git objects without hooks or filters. Cleanup only removes a registered, clean worktree identified by its stored record; it never uses force removal.
- **Task-generation providers:** Planning uses its existing `AIProvider`; patch generation uses a separate `TaskGenerationProvider`. The production default is `UnavailableTaskGenerationProvider`. `MockTaskGenerationProvider` only returns explicit task mappings and is not a general-purpose generator. The optional Copilot SDK adapter returns a strict `TaskProposal`; it never applies changes or controls verification/VGRO.
- **Repository context:** A deterministic builder reads bounded UTF-8 files from the isolated worktree, ranks paths against task keywords, excludes secrets, generated/vendor/dependency/cache/VCS content and binary files, redacts common credential patterns, and records only file count, byte count, and a context hash. It does not submit the whole repository.
- **Patch engine:** Obtains a structured proposal from the selected task-generation provider; validates the complete proposal; uses directory file descriptors and no-follow opens for patch writes; and records the complete Git diff, changed paths, file hashes, patch hash, provider/model, duration, and context hash.
- **Verification engine:** Collects Git integrity and path evidence, then invokes pytest, Ruff, and mypy only through the configured Docker sandbox service. Git metadata commands run on the host; repository test/lint/type-check code does not.
- **Docker sandbox:** Uses a locally built, digest-pinned verification image, network isolation, a read-only container root, a read/write mount of only the task worktree, Fedora SELinux relabeling, non-root UID, resource caps, timeouts, output capture, and forced container cleanup.
- **VGRO domain:** `app/vgro/decision_engine.py` evaluates typed task, worktree, patch, verification, policy-violation, and recovery-attempt evidence. It has no FastAPI, Docker, Git, or AI-provider dependency. The API supplies evidence from the task-scoped store and persists the resulting decision.
- **Recovery tracker:** Persists bounded RETRY/REPAIR attempts and remaining budgets. The task-execution route only starts a retry or repair when the latest VGRO decision explicitly authorizes it. Repair proposals receive bounded failure check names/classifications, run only in the isolated worktree, and are reverified before VGRO reevaluates.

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

## Default VGRO policy

The versioned `VGROPolicy` defaults to one retry and one repair attempt, optimization
disabled, and the mandatory check IDs `changed-paths`, `patch-integrity`,
`docker-pytest`, `docker-ruff`, and `docker-mypy`. Common environment files, secret
directories, private keys, and PEM files are prohibited. Mandatory security failures
are hard rejections. Missing or inconclusive evidence, unavailable Docker/image,
skipped checks, and unknown failure classifications require human review.

Failure checks are recoverable or transient only when their structured
`failure_classification` explicitly says so. The verifier defaults this field to
`UNKNOWN`; ordinary test failures are therefore not automatically repairable.

## Decision meanings

- `ACCEPT`: all evidence and mandatory correctness checks passed. This is not a merge,
  release, or production-deployment approval.
- `OPTIMIZE`: the correctness gate passed and policy explicitly enabled optimization.
  Benchmarking and optimization execution are not implemented.
- `REPAIR`: evidence explicitly classified a failed correctness check as recoverable
  and repair budget remains.
- `RETRY`: evidence explicitly classified a failure as transient infrastructure and
  retry budget remains.
- `REJECT`: patch integrity, path, or security policy evidence requires a hard stop.
- `HUMAN_REVIEW`: evidence is missing, ambiguous, blocked, skipped, inconsistent, or
  has exhausted the applicable budget.

## Verification state

Individual mandatory checks report `PASS`, `FAIL`, `ERROR`, or `SKIPPED`. The overall report is:

- `VERIFIED`: every mandatory check ran and passed.
- `FAILED`: an executed mandatory check failed.
- `INCOMPLETE`: mandatory evidence had an execution error or was skipped.
- `BLOCKED`: Docker or the required local verification image was unavailable.

No skipped or inconclusive check can make a task verified.

## API task lifecycle

`CREATED -> WORKTREE_READY -> PATCH_GENERATED -> PATCH_APPLIED -> VERIFYING -> VERIFIED|FAILED|INCOMPLETE|BLOCKED`

Patch proposal errors produce `REJECTED` or `FAILED`, never a successful task status. Responses omit absolute repository/worktree paths. Task evidence includes the worktree base SHA and repository name without exposing the host directory.

`GET /api/v1/task-generation/status` reports the selected task provider and availability.
`POST /api/v1/tasks/execute` orchestrates task generation, patch application, Docker
verification, VGRO evaluation, and authorized recovery. Task/evidence APIs expose safe
provider identity, model, stage, proposal state, failures, patch/report histories,
recovery attempts, and decision explanations. The default database is
`~/.local/share/asep/asep.sqlite3`; `ASEP_DATABASE_URL` selects another SQLAlchemy URL.
The `frontend/` directory contains a React/TypeScript dashboard for current task
submission/history, task evidence and diffs, repository inspection, VGRO decisions,
and read-only backend status. Repository administration and research/experiment pages
are not implemented.

## Copilot SDK boundary

The optional adapter creates a fresh `CopilotClient(mode="empty")` for a request. It
creates a session with an empty tool allowlist and disables config discovery, skills,
file hooks, host Git operations, MCP, and plugins. The session returns a Pydantic
`TaskProposal` response schema; ASEP independently validates it and still owns the
isolated patch, Docker verification, and VGRO decision. SDK session and client
lifecycles are closed after each request. Authentication uses the SDK's local
authentication behavior; no credentials are persisted or included in context.

Automated tests use fake SDK responses and never issue a live Copilot request. To
explicitly perform a live smoke test, configure `ASEP_TASK_PROVIDER=copilot-sdk` and
run:

```bash
ASEP_COPILOT_SMOKE_TEST=1 python -m app.agent.copilot_smoke
```

The smoke command is opt-in and may consume Copilot usage. It only requests and
validates a proposal; it does not apply or verify a patch. Do not treat mocked tests or
the smoke request alone as proof of autonomous coding capability.

## Known limitations

- The planning mock emits deterministic plans; task-generation mocks only return explicit
  proposal mappings and are not repository-aware code synthesis.
- Verification results depend on the exact locally built image tag. ASEP will not pull or substitute an image when it is missing.
- Docker daemon access remains a host trust boundary. The platform controls container restrictions but cannot contain a compromised Docker daemon or host kernel.
- Only explicitly classified transient/correctness failures can enter retry/repair;
  ordinary unknown failures require human review. Benchmarking and optimization
  execution are not implemented.
- Real Copilot requests remain opt-in. Automated tests use mocked SDK responses.
- No patch commits, merges, push, release, or automatic deployment are implemented.
