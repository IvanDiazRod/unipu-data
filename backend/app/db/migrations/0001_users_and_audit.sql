-- 0001: users and the audit log.
-- Portable SQL: it runs unchanged on PostgreSQL (production) and SQLite (tests).
-- Timestamps are always written by the application (never DEFAULT CURRENT_TIMESTAMP), as UTC.

CREATE TABLE users (
    id                    TEXT PRIMARY KEY,
    email                 TEXT NOT NULL,
    handle                TEXT NOT NULL,
    display_name          TEXT NOT NULL DEFAULT '',
    google_sub            TEXT,
    role                  TEXT NOT NULL DEFAULT 'student',
    account_type          TEXT NOT NULL DEFAULT 'domain',
    suspended             BOOLEAN NOT NULL DEFAULT FALSE,
    quota_bytes           BIGINT NOT NULL,
    used_bytes            BIGINT NOT NULL DEFAULT 0,
    expires_at            TIMESTAMPTZ,
    upload_allowed        BOOLEAN NOT NULL DEFAULT TRUE,
    restricted_to_shared  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at            TIMESTAMPTZ NOT NULL,
    last_seen_at          TIMESTAMPTZ,
    CONSTRAINT users_role_valid CHECK (role IN ('student', 'instructor', 'admin')),
    CONSTRAINT users_account_type_valid CHECK (account_type IN ('domain', 'temporary')),
    CONSTRAINT users_temporary_is_student CHECK (account_type <> 'temporary' OR role = 'student'),
    CONSTRAINT users_temporary_expires CHECK (account_type <> 'temporary' OR expires_at IS NOT NULL),
    CONSTRAINT users_handle_length CHECK (length(handle) >= 3 AND length(handle) <= 32),
    CONSTRAINT users_email_has_at CHECK (email LIKE '%@%'),
    CONSTRAINT users_quota_not_negative CHECK (quota_bytes >= 0 AND used_bytes >= 0)
);

CREATE UNIQUE INDEX users_email_unique ON users (lower(email));
CREATE UNIQUE INDEX users_handle_unique ON users (lower(handle));
CREATE UNIQUE INDEX users_google_sub_unique ON users (google_sub) WHERE google_sub IS NOT NULL;
CREATE INDEX users_admins ON users (id) WHERE role = 'admin';

-- The audit log (FR-25.5). No foreign key to users: the record must outlive whatever it is about.
CREATE TABLE audit_log (
    id           TEXT PRIMARY KEY,
    created_at   TIMESTAMPTZ NOT NULL,
    actor_id     TEXT,
    action       TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_id    TEXT,
    details      TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX audit_log_created ON audit_log (created_at);
CREATE INDEX audit_log_target ON audit_log (target_type, target_id);
