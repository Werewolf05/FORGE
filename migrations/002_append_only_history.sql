ALTER TABLE patches RENAME TO patches_legacy;
CREATE TABLE patches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    patch_id VARCHAR(128) NOT NULL UNIQUE,
    version INTEGER NOT NULL,
    patch_sha256 VARCHAR(128) NOT NULL,
    patch_size INTEGER NOT NULL,
    diff TEXT NOT NULL,
    changed_files JSON NOT NULL DEFAULT '[]',
    file_changes JSON NOT NULL DEFAULT '[]',
    changed_file_hashes JSON NOT NULL DEFAULT '{}',
    created_at DATETIME NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    CONSTRAINT uq_patch_task_version UNIQUE(task_id, version)
);
INSERT INTO patches (
    id, task_id, patch_id, version, patch_sha256, patch_size, diff,
    changed_files, file_changes, changed_file_hashes, created_at, summary
)
SELECT id, task_id, patch_id, 1, patch_sha256, patch_size, diff,
       changed_files, file_changes, changed_file_hashes, created_at, summary
FROM patches_legacy;
DROP TABLE patches_legacy;
CREATE INDEX ix_patches_task_created ON patches(task_id, created_at);

ALTER TABLE verification_checks RENAME TO verification_checks_legacy;
ALTER TABLE verification_reports RENAME TO verification_reports_legacy;
CREATE TABLE verification_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id VARCHAR(64) NOT NULL UNIQUE,
    task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    sequence INTEGER NOT NULL,
    status VARCHAR(32) NOT NULL,
    summary TEXT NOT NULL,
    generated_at DATETIME NOT NULL,
    docker_available BOOLEAN NOT NULL DEFAULT 0,
    image_available BOOLEAN NOT NULL DEFAULT 0,
    CONSTRAINT ck_report_sequence_positive CHECK(sequence > 0),
    CONSTRAINT uq_report_task_sequence UNIQUE(task_id, sequence)
);
INSERT INTO verification_reports (
    id, report_id, task_id, sequence, status, summary,
    generated_at, docker_available, image_available
)
SELECT id, 'report-legacy-' || id, task_id, 1, status, summary,
       generated_at, docker_available, image_available
FROM verification_reports_legacy;
CREATE TABLE verification_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL REFERENCES verification_reports(id) ON DELETE CASCADE,
    check_id VARCHAR(128) NOT NULL,
    check_name VARCHAR(255) NOT NULL,
    command JSON NOT NULL DEFAULT '[]',
    status VARCHAR(32) NOT NULL,
    failure_classification VARCHAR(64) NOT NULL DEFAULT 'UNKNOWN',
    commands JSON NOT NULL DEFAULT '[]',
    mandatory BOOLEAN NOT NULL DEFAULT 1,
    exit_code INTEGER,
    duration_ms INTEGER,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    timestamp DATETIME NOT NULL
);
INSERT INTO verification_checks (
    id, report_id, check_id, check_name, command, status,
    failure_classification, commands, mandatory, exit_code, duration_ms,
    stdout, stderr, timestamp
)
SELECT id, report_id, check_id, check_name, command, status,
       failure_classification, commands, mandatory, exit_code, duration_ms,
       stdout, stderr, timestamp
FROM verification_checks_legacy;
DROP TABLE verification_checks_legacy;
DROP TABLE verification_reports_legacy;
CREATE INDEX ix_reports_task_generated ON verification_reports(task_id, generated_at);
CREATE INDEX ix_checks_report ON verification_checks(report_id);

ALTER TABLE recovery_attempts RENAME TO recovery_attempts_legacy;
CREATE TABLE recovery_attempts (
    attempt_id VARCHAR(64) PRIMARY KEY,
    task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    attempt_number INTEGER NOT NULL CHECK(attempt_number > 0),
    attempt_type VARCHAR(32) NOT NULL,
    previous_decision VARCHAR(32) NOT NULL,
    triggering_reason_codes JSON NOT NULL DEFAULT '[]',
    result VARCHAR(32) NOT NULL,
    timestamp DATETIME NOT NULL,
    remaining_retry_budget INTEGER NOT NULL DEFAULT 0 CHECK(remaining_retry_budget >= 0),
    remaining_repair_budget INTEGER NOT NULL DEFAULT 0 CHECK(remaining_repair_budget >= 0),
    CONSTRAINT uq_attempt_task_number UNIQUE(task_id, attempt_number)
);
INSERT INTO recovery_attempts (
    attempt_id, task_id, attempt_number, attempt_type, previous_decision,
    triggering_reason_codes, result, timestamp, remaining_retry_budget,
    remaining_repair_budget
)
SELECT attempt_id, task_id,
       ROW_NUMBER() OVER (PARTITION BY task_id ORDER BY timestamp, attempt_id),
       attempt_type, previous_decision, triggering_reason_codes, result, timestamp,
       remaining_retry_budget, remaining_repair_budget
FROM recovery_attempts_legacy;
DROP TABLE recovery_attempts_legacy;
CREATE INDEX ix_attempts_task_timestamp ON recovery_attempts(task_id, timestamp);

ALTER TABLE task_budgets RENAME TO task_budgets_legacy;
CREATE TABLE task_budgets (
    task_id VARCHAR(64) PRIMARY KEY REFERENCES tasks(task_id),
    retry_remaining INTEGER NOT NULL DEFAULT 0 CHECK(retry_remaining >= 0),
    repair_remaining INTEGER NOT NULL DEFAULT 0 CHECK(repair_remaining >= 0),
    updated_at DATETIME NOT NULL
);
INSERT INTO task_budgets(task_id, retry_remaining, repair_remaining, updated_at)
SELECT task_id, retry_remaining, repair_remaining, updated_at FROM task_budgets_legacy;
DROP TABLE task_budgets_legacy;

CREATE INDEX ix_decisions_task_created ON vgro_decisions(task_id, created_at);
CREATE INDEX ix_experiments_task_created ON experiments(task_id, created_at);
