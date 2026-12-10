-- 0003: server-side sessions (FR-1.5, FR-1.6).
-- `id` is the SHA-256 of the token in the cookie, never the token itself: a leaked database does not leak sessions.

CREATE TABLE sessions (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at    TIMESTAMPTZ NOT NULL,
    last_seen_at  TIMESTAMPTZ NOT NULL,
    CONSTRAINT sessions_id_is_a_sha256 CHECK (length(id) = 64)
);

CREATE INDEX sessions_user ON sessions (user_id);
CREATE INDEX sessions_last_seen ON sessions (last_seen_at);
