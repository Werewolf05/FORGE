# ASEP security model

## Trust boundaries

- The original repository working tree is never used as a patch destination. Dirty repositories are refused; clean repositories get a detached worktree at the recorded base commit.
- Worktrees are registered with checkout disabled, then populated from Git objects without running repository hooks, smudge/clean filters, or checkout commands. Host Git is invoked with global/system configuration isolated, local filter drivers neutralized, and filesystem-monitor hooks disabled.
- The task worktree is the only writable host path mounted into verification. The host executes Git metadata operations only; pytest, Ruff, and mypy run inside Docker.
- The Docker CLI/daemon and host kernel are trusted infrastructure. Container controls reduce exposure but do not protect against a compromised daemon or kernel.

## Docker-enforced verification

Build the required local image from the project root:

```bash
docker build --file Dockerfile.verification --tag asep-verification:0.1.0 .
```

Verification checks for a responding Docker daemon and the exact local image before running. It never pulls a replacement image or falls back to host execution. A missing daemon/image produces `BLOCKED`; a missing tool in the container is `SKIPPED`; timeouts and execution exceptions are `ERROR`. Every container is named uniquely and removed with `docker rm --force` in a `finally` path.

The container uses a digest-pinned Python base image and pinned Python dependencies, a date-pinned Debian snapshot and Git package, no network, a read-only root filesystem, a size-limited temporary filesystem, and a single read/write task-worktree bind mount. The bind mount uses Docker's private SELinux `:Z` relabel option for Fedora; this changes the isolated worktree's SELinux label, not the original repository. The container runs with the invoking non-root UID/GID, dropped Linux capabilities, `no-new-privileges`, CPU/memory/PID/file-descriptor caps, and a 120-second per-command timeout. No host home directory, Docker socket, host environment, or credentials are mounted or passed.

## Patch path controls

- Proposals are fully validated before any write.
- Absolute paths, drive paths, backslashes, traversal, sensitive/case-variant names, binary content, and unsupported extensions are rejected.
- Existing symlinks and symlinked parent components are rejected.
- Repository symlinks that escape the worktree and hard-linked patch targets are rejected.
- Writes use directory file descriptors, `O_NOFOLLOW`, exclusive temporary files, and atomic replacement.
- File and complete patch size caps are enforced; failed applications restore captured file contents.
- New, modified, deleted, and renamed files are represented in the patch evidence.

## VGRO-authorized recovery

The recovery endpoint does not accept a decision label as authority. Before reserving any
work, the orchestrator loads the latest persisted decision for the requested task,
requires `RETRY` or `REPAIR`, confirms the decision's task and policy version, and
recomputes its canonical SHA-256 evaluation fingerprint from the current patch, report,
task state, policy, and remaining budgets. A changed or missing evidence reference fails
closed. Each decision ID can reserve only one attempt.

Budget decrement and insertion of the `STARTED` attempt, including its decision ID,
correlation ID, patch reference, and budget snapshot, are a single SQLite transaction.
Unique constraints prevent duplicate per-task attempt numbers, duplicate use of one
decision, and concurrent active attempts. Completed records preserve the terminal
outcome, timestamps, verification report ID, resulting patch ID, and subsequent VGRO
decision ID. Attempts left running beyond the configured timeout plus a 60-second
startup grace period are recorded as `ABORTED`; prior-milestone reservations are also
migrated to `ABORTED` because they did not execute recovery.

Only explicit `TRANSIENT_INFRASTRUCTURE` failures authorize retries. Known Docker
transport/runtime startup errors are classified from a conservative message allowlist;
ordinary command/test failures, timeouts, unknown errors, and security failures are not
reinterpreted as transient. A retry executes the entire verification suite through the
restricted Docker sandbox. If Docker or the verification image is unavailable, the
result remains `BLOCKED`; no repository test command runs on the host.

Repairs require a configured `RepairProvider`, which only returns a structured candidate
proposal and cannot authorize recovery or write files. ASEP applies proposals through
the existing no-follow, path-restricted patch service inside the task worktree. The
original repository is never changed. Every accepted candidate receives a new patch ID
and SHA-256 artifact, then must pass full Docker verification and a fresh persisted VGRO
evaluation. Provider context contains task/repository summaries and structured failed
check fields, but not absolute paths or raw Docker output. No provider is configured by
default, so an authorized repair is recorded as `BLOCKED`. There is no automatic merge,
push, deployment, or benchmark execution.

The provider registry defaults to `unavailable`; `mock` is deterministic and test-only.
Provider responses are typed and malformed, refused, unavailable, or timed-out responses are
recorded as blocked/failed outcomes without applying changes. ASEP does not automate VS Code
Copilot or scrape private endpoints. The optional official SDK adapter uses the user's local
Copilot CLI authentication, stores no credentials, denies every tool permission, and receives
only bounded redacted source snippets and structured evidence. Enabling it sends those snippets
to GitHub Copilot; raw logs, secrets, and repository paths are not sent.

Recovery is bounded by the policy retry/repair budgets, `ASEP_MAX_RECOVERY_ATTEMPTS`
(default 2 per task), and `ASEP_RECOVERY_TIMEOUT_SECONDS` (default 300 seconds, maximum
1800). Configured repair providers must honor the timeout passed to their proposal method.

## Evidence and status semantics

Patch SHA-256 is checked against the actual worktree diff. Changed paths are independently read from Git status and checked for path escape/symlink conditions; existing changed files are hashed. Mandatory checks have `PASS`, `FAIL`, `ERROR`, or `SKIPPED` outcomes. Overall `VERIFIED` is possible only when every mandatory check actually executed and passed. Missing prerequisites produce `BLOCKED`; missing/inconclusive evidence produces `INCOMPLETE`; an executed failed mandatory check produces `FAILED`.

Tasks, worktrees, patches, verification reports/checks, decisions, recovery attempts/budgets,
and experiment records are stored in SQLite and survive process restarts. Every database
connection enables SQLite foreign-key enforcement. Schema updates use ordered SQL migration
files and are recorded in `schema_migrations`; the runner upgrades the older schema while
preserving existing rows. The database file is restricted to owner read/write permissions.
API responses omit absolute host paths. Verification summary/history responses also omit
raw stdout/stderr and command detail; full logs remain in the local database and must be
treated as sensitive.

## VGRO decision gate

VGRO is a deterministic domain component. It consumes the stored task lifecycle,
worktree base commit, patch artifact and digest, verification report/check statuses,
failure classifications, configured policy, and recorded attempt history. It never
consumes an AI agent's assertion that a patch is correct.

Before any positive decision, VGRO checks task ownership across evidence records,
recomputes the patch SHA-256 and byte size, requires the independent
`patch-integrity` check to pass, and requires every policy-mandated check to be present
and backed by a recorded command and successful exit code. The default required checks
are changed-path validation, patch integrity,
pytest, Ruff, and mypy. Blocked/incomplete reports, unavailable Docker/image, missing
or skipped checks, errors, inconsistent task state, and unknown failure
classifications cannot yield `ACCEPT` or `OPTIMIZE`.

Security failures, prohibited path changes, invalid patch hashes, and failed patch
integrity checks yield `REJECT`. A test failure is not assumed repairable: only an
explicit `RECOVERABLE_CORRECTNESS` classification with repair budget permits a
`REPAIR` recommendation. `RETRY` requires an explicit
`TRANSIENT_INFRASTRUCTURE` classification and retry budget. Unknown or conflicting
classifications require human review. Defaults permit at most one retry and one repair. Attempts and remaining budgets are
stored durably per task. The attempt insert and corresponding budget decrement share a
single transaction; conditional updates, nonnegative database checks, and unique
`(task_id, attempt_number)` constraints prevent concurrent double-spend and duplicate
numbering. A rolled-back write leaves both the budget and attempt history unchanged.

Every decision records a policy version, reason codes, human-readable reasons,
evidence references, remaining budgets, and human-approval requirement. Evaluation
is read-only with respect to the task/worktree lifecycle. `ACCEPT` means only that
the stored evidence passed this gate; it does not authorize commit, merge, release,
optimization execution, or production deployment. Release remains a future
human-gated capability.

`POST /api/v1/tasks/{task_id}/evaluate` evaluates task-scoped evidence and appends a
decision record; `GET /api/v1/tasks/{task_id}/decision` retrieves the latest decision,
and `/decisions` returns chronological history. Patch and verification histories are
available at `/patches` and `/verification-history`; `/recovery` returns task-scoped
budgets/history and `/recovery/execute` runs only a current persisted authorization.
The older `/recovery-attempts` POST path is an execution alias, not a way to reserve a
budget without running. Experiment records are created, listed, retrieved, and
lifecycle-updated beneath `/experiments`. Decision and recovery responses contain opaque
references rather than host filesystem paths, Docker output, or raw provider details.

Evaluation fingerprints are SHA-256 digests of canonical JSON containing stable task,
patch/hash, verification-check, policy, attempt, and remaining-budget evidence. Timestamp
fields are excluded, so equivalent evaluation inputs reproduce the same digest.
Experiment metadata is size-limited and rejects common credential-like field names.
Experiments are separate from decisions and do not execute optimization workloads.

## Running tests

Unit/security tests (including mocked Docker behavior):

```bash
pytest -q
```

Actual Docker integration tests (not mocked; require the Docker daemon and image):

```bash
docker build --file Dockerfile.verification --tag asep-verification:0.1.0 .
pytest -q tests/integration/test_docker_sandbox.py
```

The integration test skips if Docker or the image is unavailable. A skipped integration test is not evidence that Docker verification passed.

## Database configuration and migration

The default database is `sqlite:///./asep.db`. Set `ASEP_DATABASE_URL` to another
SQLAlchemy SQLite URL as needed. Pending migrations are applied during app initialization;
run `python -m app.db.migrate` to apply/report schema version explicitly. This milestone's
migration runner supports SQLite only. The local database contains full patch diffs and
verification output; do not expose or share it without reviewing its contents.
