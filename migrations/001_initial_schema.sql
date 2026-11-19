PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'CREATED',
    worktree_path TEXT,
    base_commit_sha TEXT,
    created_at TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS worktrees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL UNIQUE,
    original_repository_path TEXT NOT NULL,
    worktree_path TEXT NOT NULL,
    base_commit_sha TEXT NOT NULL,
    created_at TEXT NOT NULL,
    dirty_repository INTEGER NOT NULL DEFAULT 0,
    cleanup_completed INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS patches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL UNIQUE,
    patch_id TEXT NOT NULL,
    patch_sha256 TEXT NOT NULL,
    patch_size INTEGER NOT NULL,
    diff TEXT NOT NULL,
    changed_files TEXT NOT NULL DEFAULT '[]',
    file_changes TEXT NOT NULL DEFAULT '[]',
    changed_file_hashes TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS verification_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    summary TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    docker_available INTEGER NOT NULL DEFAULT 0,
    image_available INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS verification_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    check_id TEXT NOT NULL,
    check_name TEXT NOT NULL,
    command TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    failure_classification TEXT NOT NULL DEFAULT 'UNKNOWN',
    commands TEXT NOT NULL DEFAULT '[]',
    mandatory INTEGER NOT NULL DEFAULT 1,
    exit_code INTEGER,
    duration_ms INTEGER,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    timestamp TEXT NOT NULL,
    FOREIGN KEY(report_id) REFERENCES verification_reports(id)
);

CREATE TABLE IF NOT EXISTS vgro_decisions (
    decision_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    explanation TEXT NOT NULL,
    reason_codes TEXT NOT NULL DEFAULT '[]',
    reasons TEXT NOT NULL DEFAULT '[]',
    evidence_references TEXT NOT NULL DEFAULT '[]',
    policy_version TEXT NOT NULL,
    another_attempt_permitted INTEGER NOT NULL DEFAULT 0,
    remaining_retry_budget INTEGER NOT NULL DEFAULT 0,
    remaining_repair_budget INTEGER NOT NULL DEFAULT 0,
    human_approval_required INTEGER NOT NULL DEFAULT 0,
    evaluation_fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS recovery_attempts (
    attempt_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    attempt_type TEXT NOT NULL,
    previous_decision TEXT NOT NULL,
    triggering_reason_codes TEXT NOT NULL DEFAULT '[]',
    result TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    remaining_retry_budget INTEGER NOT NULL DEFAULT 0,
    remaining_repair_budget INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS task_budgets (
    task_id TEXT PRIMARY KEY,
    retry_remaining INTEGER NOT NULL DEFAULT 0,
    repair_remaining INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    metadata TEXT NOT NULL DEFAULT '{}',
    evaluation_fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
