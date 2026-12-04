# ASEP roadmap

## Milestone 1: foundation

- issue intake and Pydantic validation
- repository inspection with configured path restrictions
- deterministic mock planning

## Milestone 2.1: security corrections and verification foundation

Implemented, then independently validated before being considered complete:

- isolated worktrees with dirty-repository refusal and safe cleanup
- proposal-wide path/size validation and safe, atomic patch writes
- complete patch/evidence for created, modified, deleted, and renamed files
- task-scoped in-memory evidence storage
- Docker-only repository test, lint, and type-check execution
- explicit verification statuses and actual Git-state checks

## Milestone 2 readiness gate

VGRO development was gated on:

- `pytest -q`, `ruff check .`, and `mypy app` pass
- the verification Docker image builds successfully
- the actual Docker integration tests pass (not only mocked Docker tests)
- task evidence and worktree integrity tests pass

## Milestone 3.0: deterministic VGRO decision engine

Implemented:

- independent Pydantic VGRO domain models and deterministic decision engine
- task/patch/verification ownership checks and independent patch digest validation
- mandatory-check, security, prohibited-path, and missing-evidence decision rules
- bounded RETRY/REPAIR recommendations and the initial in-memory attempt tracker
- policy version, structured reason codes, and evidence references in results
- task-scoped evaluation and latest-decision API endpoints

Recovery execution is not implemented. Ordinary failures remain unclassified unless
trusted structured evidence explicitly marks them recoverable or transient. Optimization
eligibility is a decision only; no benchmarks or optimization runs occur. `ACCEPT` does
not imply human approval to merge or deploy.

Milestone 3.1 replaces the initial in-memory tracker with durable budget/attempt records.

## Milestone 3.1: persistent evidence and experiment foundation

Implemented:

- SQLite/SQLAlchemy task, worktree, patch, verification report/check, decision,
  recovery-attempt/budget, and experiment persistence
- Versioned SQL migration runner, SQLite foreign-key enforcement, and preservation of
  rows when upgrading from the initial schema
- Append-only per-task patch and verification histories and immutable VGRO decision history
- Atomic durable recovery budget decrement + attempt insertion with unique attempt numbers
- Deterministic canonical SHA-256 evaluation fingerprints over stable evaluation evidence
- Task-scoped APIs for evidence histories, decisions, recovery state/attempts, and experiments
- SQLite restart, migration, transaction rollback, budget concurrency, and API persistence tests

The database URL is configurable with `ASEP_DATABASE_URL`; SQLite is the default and PostgreSQL is supported with the optional `psycopg` driver.
backend at this milestone. Experiment records have a lifecycle but do not run benchmark
or optimization workloads.

## Milestone 3.2: bounded autonomous recovery execution

Implemented:

- persisted VGRO decisions are the only retry/repair authorization; current task evidence and
  SHA-256 evaluation fingerprints are checked before reservation
- atomic budget decrement + decision-linked `STARTED` attempt records, with one-attempt-per-
  decision, active-attempt, and per-task attempt-count constraints
- Docker-only retry verification for explicitly classified transient failures
- optional proposal-only repair provider interface, validated managed-worktree application,
  immutable patch IDs/hashes, and mandatory full Docker verification
- persistent attempt lifecycle/outcome fields, subsequent-decision linkage, correlation IDs,
  and startup recovery of timed-out attempts as `ABORTED`
- automatic VGRO reevaluation after each completed action; bounded continuation, API
  execution/history, and SQLite-backed orchestration tests

No repair provider is configured by default. Such attempts are durably recorded as
`BLOCKED`; unknown, permanent, security, or inconclusive failures are never retried.
Recovery does not merge, push, deploy, benchmark, or optimize.

## Milestone 3.3: autonomous repair provider integration

Implemented:

- typed proposal-only repair contracts with legacy response normalization
- explicit provider registry with deterministic test mock and unavailable default
- fail-closed handling for refusal, unavailable, malformed, and timeout responses
- provider context restricted to repository inventory and structured failed checks

## Milestone 3.4: official Copilot SDK repair provider

Implemented:

- optional `github-copilot-sdk` adapter using the official Python SDK and local CLI login
- SDK empty mode, no tools/MCP/plugins/skills, and deny-all permission handling
- bounded redacted worktree source context and strict structured JSON proposal parsing
- explicit unavailable/authentication/entitlement/rate-limit/timeout failure outcomes

The adapter remains proposal-only. ASEP still owns authorization, patch application, Docker
verification, evidence persistence, and VGRO reevaluation. No automatic provider fallback occurs.

## Milestone 3.5: end-to-end validation and reproducible evaluation

Implemented:

- disposable end-to-end repair lifecycle coverage with persisted patch, verification, decision,
  and recovery audit history
- versioned deterministic benchmark dataset covering correctness, integrity, security, evidence,
  infrastructure, recovery, and exhausted-budget scenarios
- Baseline A, controlled unsafe Baseline B, VGRO-gated evaluation, explicit metrics, ablation
  configuration, and JSON/CSV export
- repeatability tests for deterministic mock-provider benchmark results

The benchmark is simulated evidence evaluation except for existing Docker integration tests.
It does not claim model quality or real-provider performance.

## Milestone 4.4: repository-grounded task generation

Implemented:

- separate task-generation provider contract, safe bounded repository context, and strict
  structured proposal validation
- unavailable default, explicit fixture-only mock proposals, and optional Copilot SDK adapter
- execution-service integration through managed worktrees, Docker verification, persistence,
  VGRO, and existing bounded recovery authorization
- provider availability and safe generation outcomes exposed to the API and dashboard
- deterministic security/provider tests and an opt-in live-provider smoke-test command

No live Copilot request is made by tests or normal application startup. Provider authentication
and real-world model quality remain unverified; an unavailable provider fails closed.

## Later milestones

- benchmarks and optimization evidence
- multi-process/multi-host coordination
- release-candidate review and explicit human approval
