-- 0004: dataset versions and files, and chunked uploads (F06: FR-6.7, FR-26.2; each upload creates an immutable version).
-- Profiling results (tables, statistics, charts) arrive with the worker; `profile_status` is what it will claim work by.

CREATE TABLE dataset_versions (
    id              TEXT PRIMARY KEY,
    dataset_id      TEXT NOT NULL REFERENCES datasets (id) ON DELETE CASCADE,
    number          INTEGER NOT NULL,
    created_by      TEXT NOT NULL REFERENCES users (id),
    created_at      TIMESTAMPTZ NOT NULL,
    note            TEXT NOT NULL DEFAULT '',
    total_bytes     BIGINT NOT NULL,
    profile_status  TEXT NOT NULL DEFAULT 'pending',
    CONSTRAINT versions_number_positive CHECK (number >= 1),
    CONSTRAINT versions_bytes_not_negative CHECK (total_bytes >= 0),
    CONSTRAINT versions_profile_status_valid CHECK (profile_status IN ('pending', 'running', 'done', 'failed')),
    CONSTRAINT versions_number_unique UNIQUE (dataset_id, number)
);

CREATE INDEX dataset_versions_pending ON dataset_versions (created_at) WHERE profile_status = 'pending';

CREATE TABLE dataset_files (
    id           TEXT PRIMARY KEY,
    version_id   TEXT NOT NULL REFERENCES dataset_versions (id) ON DELETE CASCADE,
    filename     TEXT NOT NULL,
    kind         TEXT NOT NULL,
    size_bytes   BIGINT NOT NULL,
    sha256       TEXT NOT NULL,
    storage_key  TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL,
    CONSTRAINT files_kind_valid CHECK (kind IN ('csv', 'tsv', 'xlsx', 'xls', 'json', 'jsonl')),
    CONSTRAINT files_size_positive CHECK (size_bytes >= 1),
    CONSTRAINT files_sha256_length CHECK (length(sha256) = 64),
    CONSTRAINT files_filename_length CHECK (length(filename) >= 1 AND length(filename) <= 200)
);

CREATE UNIQUE INDEX dataset_files_storage_key ON dataset_files (storage_key);
CREATE INDEX dataset_files_version ON dataset_files (version_id);

-- One row per file being uploaded. The declared size is reserved from the owner's quota when the session starts
-- (FR-26.2) and given back if the session is aborted, expires or is rejected.
CREATE TABLE uploads (
    id             TEXT PRIMARY KEY,
    dataset_id     TEXT NOT NULL REFERENCES datasets (id) ON DELETE CASCADE,
    owner_id       TEXT NOT NULL REFERENCES users (id),
    filename       TEXT NOT NULL,
    kind           TEXT NOT NULL,
    declared_size  BIGINT NOT NULL,
    chunk_size     BIGINT NOT NULL,
    total_chunks   INTEGER NOT NULL,
    status         TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL,
    expires_at     TIMESTAMPTZ NOT NULL,
    version_id     TEXT REFERENCES dataset_versions (id) ON DELETE SET NULL,
    CONSTRAINT uploads_status_valid CHECK (status IN ('open', 'completing', 'completed', 'aborted', 'expired')),
    CONSTRAINT uploads_sizes_positive CHECK (declared_size >= 1 AND chunk_size >= 1 AND total_chunks >= 1),
    CONSTRAINT uploads_kind_valid CHECK (kind IN ('csv', 'tsv', 'xlsx', 'xls', 'json', 'jsonl'))
);

CREATE INDEX uploads_owner_status ON uploads (owner_id, status);
CREATE INDEX uploads_dataset ON uploads (dataset_id);
CREATE INDEX uploads_open_expiry ON uploads (expires_at) WHERE status IN ('open', 'completing');

CREATE TABLE upload_chunks (
    upload_id   TEXT NOT NULL REFERENCES uploads (id) ON DELETE CASCADE,
    n           INTEGER NOT NULL,
    size_bytes  BIGINT NOT NULL,
    sha256      TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (upload_id, n),
    CONSTRAINT chunks_n_not_negative CHECK (n >= 0),
    CONSTRAINT chunks_size_positive CHECK (size_bytes >= 1)
);
