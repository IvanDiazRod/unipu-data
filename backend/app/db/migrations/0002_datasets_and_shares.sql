-- 0002: datasets and who they are shared with (F02 visibility, F04 sharing).
-- Versions, tables, profiles and files arrive with the upload feature (F06).

CREATE TABLE datasets (
    id           TEXT PRIMARY KEY,
    owner_id     TEXT NOT NULL REFERENCES users (id),
    slug         TEXT NOT NULL,
    title        TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    visibility   TEXT NOT NULL,
    hidden       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL,
    deleted_at   TIMESTAMPTZ,
    CONSTRAINT datasets_visibility_valid CHECK (visibility IN ('public', 'domain', 'private')),
    CONSTRAINT datasets_slug_length CHECK (length(slug) >= 1 AND length(slug) <= 100),
    CONSTRAINT datasets_title_not_empty CHECK (length(title) >= 1)
);

-- A slug is unique among one owner's live datasets (the URL is /{owner}/{slug}); a deleted one frees its slug.
CREATE UNIQUE INDEX datasets_owner_slug_unique ON datasets (owner_id, lower(slug)) WHERE deleted_at IS NULL;
CREATE INDEX datasets_owner ON datasets (owner_id);
CREATE INDEX datasets_visibility ON datasets (visibility) WHERE deleted_at IS NULL;

CREATE TABLE dataset_shares (
    dataset_id  TEXT NOT NULL REFERENCES datasets (id) ON DELETE CASCADE,
    user_id     TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (dataset_id, user_id)
);

CREATE INDEX dataset_shares_user ON dataset_shares (user_id);
