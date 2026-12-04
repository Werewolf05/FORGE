CREATE TABLE execution_attempts (
    execution_id VARCHAR(64) PRIMARY KEY NOT NULL,
    task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number > 0),
    worker_id VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED', 'ABANDONED')),
    started_at TIMESTAMP NOT NULL,
    heartbeat_at TIMESTAMP NOT NULL,
    lease_expires_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    failure_reason TEXT,
    CONSTRAINT uq_execution_task_attempt UNIQUE (task_id, attempt_number)
);
CREATE UNIQUE INDEX uq_execution_active_task
    ON execution_attempts(task_id)
    WHERE status = 'RUNNING';
CREATE INDEX ix_execution_lease_expiry
    ON execution_attempts(status, lease_expires_at);
