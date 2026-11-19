ALTER TABLE patches RENAME TO patches_before_identity_upgrade;
CREATE TABLE patches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id VARCHAR(64) NOT NULL REFERENCES tasks(task_id),
    patch_id VARCHAR(128) NOT NULL,
    version INTEGER NOT NULL CHECK(version > 0),
    patch_sha256 VARCHAR(128) NOT NULL,
    patch_size INTEGER NOT NULL,
    diff TEXT NOT NULL,
    changed_files JSON NOT NULL DEFAULT '[]',
    file_changes JSON NOT NULL DEFAULT '[]',
    changed_file_hashes JSON NOT NULL DEFAULT '{}',
    created_at DATETIME NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    CONSTRAINT uq_patch_task_version UNIQUE(task_id, version),
    CONSTRAINT uq_patch_task_id UNIQUE(task_id, patch_id)
);
INSERT INTO patches (
    id, task_id, patch_id, version, patch_sha256, patch_size, diff,
    changed_files, file_changes, changed_file_hashes, created_at, summary
)
SELECT id, task_id, patch_id, version, patch_sha256, patch_size, diff,
       changed_files, file_changes, changed_file_hashes, created_at, summary
FROM patches_before_identity_upgrade;
DROP TABLE patches_before_identity_upgrade;
CREATE INDEX ix_patches_task_created ON patches(task_id, created_at);
