ALTER TABLE recovery_attempts RENAME TO recovery_attempts_before_execution_audit;
DROP INDEX ix_attempts_task_timestamp;
CREATE TABLE recovery_attempts (
    attempt_id VARCHAR(64) PRIMARY KEY NOT NULL,
    task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    attempt_number INTEGER NOT NULL CHECK(attempt_number > 0),
    attempt_type VARCHAR(32) NOT NULL,
    previous_decision VARCHAR(32) NOT NULL,
    triggering_reason_codes JSON NOT NULL DEFAULT '[]',
    result VARCHAR(32) NOT NULL,
    timestamp DATETIME NOT NULL,
    authorizing_decision_id VARCHAR(64) REFERENCES vgro_decisions(decision_id),
    correlation_id VARCHAR(64) NOT NULL DEFAULT '',
    started_at DATETIME,
    ended_at DATETIME,
    original_patch_id VARCHAR(128),
    resulting_patch_id VARCHAR(128),
    verification_report_id VARCHAR(64) REFERENCES verification_reports(report_id),
    subsequent_decision_id VARCHAR(64) REFERENCES vgro_decisions(decision_id),
    failure_reason TEXT,
    remaining_retry_budget INTEGER NOT NULL DEFAULT 0 CHECK(remaining_retry_budget >= 0),
    remaining_repair_budget INTEGER NOT NULL DEFAULT 0 CHECK(remaining_repair_budget >= 0),
    CONSTRAINT uq_attempt_task_number UNIQUE(task_id, attempt_number)
);
INSERT INTO recovery_attempts (
    attempt_id, task_id, attempt_number, attempt_type, previous_decision,
    triggering_reason_codes, result, timestamp, authorizing_decision_id,
    correlation_id, started_at, ended_at, failure_reason,
    remaining_retry_budget, remaining_repair_budget
)
SELECT
    old.attempt_id, old.task_id, old.attempt_number, old.attempt_type,
    old.previous_decision, old.triggering_reason_codes,
    CASE WHEN old.result = 'STARTED' THEN 'ABORTED' ELSE old.result END,
    old.timestamp, NULL,
    old.attempt_id, old.timestamp, old.timestamp,
    CASE WHEN old.result = 'STARTED'
         THEN 'Prior milestone recorded a reservation but did not execute recovery.'
         ELSE NULL END,
    old.remaining_retry_budget, old.remaining_repair_budget
FROM recovery_attempts_before_execution_audit AS old;
DROP TABLE recovery_attempts_before_execution_audit;
CREATE INDEX ix_attempts_task_timestamp ON recovery_attempts(task_id, timestamp);
CREATE UNIQUE INDEX uq_attempt_authorizing_decision
    ON recovery_attempts(task_id, authorizing_decision_id)
    WHERE authorizing_decision_id IS NOT NULL;
CREATE UNIQUE INDEX uq_attempt_active_task
    ON recovery_attempts(task_id)
    WHERE result = 'STARTED';
