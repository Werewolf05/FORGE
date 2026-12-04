ALTER TABLE tasks ADD COLUMN queue_state VARCHAR(32) NOT NULL DEFAULT 'QUEUED';
ALTER TABLE tasks ADD COLUMN queue_priority INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN cancellation_requested BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tasks ADD COLUMN available_at TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00';

UPDATE tasks
SET queue_state = CASE
    WHEN status = 'VERIFIED' THEN 'COMPLETED'
    WHEN status IN ('FAILED', 'REJECTED', 'INCOMPLETE', 'BLOCKED', 'HUMAN_REVIEW_REQUIRED') THEN 'FAILED'
    WHEN task_id IN (
        SELECT task_id FROM execution_attempts WHERE status = 'RUNNING'
    ) THEN 'RUNNING'
    ELSE 'QUEUED'
END;

CREATE INDEX ix_tasks_queue_schedule
    ON tasks(queue_state, available_at, queue_priority DESC, created_at);

CREATE TABLE task_dependencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    depends_on_task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    CONSTRAINT ck_task_dependency_not_self CHECK (task_id != depends_on_task_id),
    CONSTRAINT uq_task_dependency UNIQUE (task_id, depends_on_task_id)
);

CREATE TABLE workers (
    worker_id VARCHAR(128) PRIMARY KEY NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 1,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    last_heartbeat_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX ix_workers_owner_id ON workers(owner_id);

CREATE TABLE queue_locks (
    lock_id VARCHAR(32) PRIMARY KEY NOT NULL
);
