
-- 0005: dataset metadata, categories and tags (F06, F07, NFR-11).
-- Existing datasets receive safe defaults. New dataset creation will require
-- an explicit license and personal-data legal-basis confirmation.

-- --------------------------------------------------------------------------
-- Categories
-- --------------------------------------------------------------------------

CREATE TABLE categories (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 0,

    CONSTRAINT categories_name_unique UNIQUE (name),
    CONSTRAINT categories_name_length
        CHECK (length(trim(name)) BETWEEN 1 AND 80),
    CONSTRAINT categories_sort_order_nonnegative
        CHECK (sort_order >= 0)
);

INSERT INTO categories (id, name, sort_order) VALUES
    ('health', 'Health', 1),
    ('economics', 'Economics', 2),
    ('education', 'Education', 3),
    ('sports', 'Sports', 4),
    ('computer-science', 'Computer Science', 5),
    ('other', 'Other', 6);

-- --------------------------------------------------------------------------
-- Additional dataset metadata
-- --------------------------------------------------------------------------

ALTER TABLE datasets
    ADD COLUMN license TEXT NOT NULL DEFAULT 'unknown'
    CHECK (
        license IN (
            'cc0',
            'cc_by_4_0',
            'cc_by_sa_4_0',
            'cc_by_nc_4_0',
            'odbl',
            'mit',
            'other',
            'unknown'
        )
    );

ALTER TABLE datasets
    ADD COLUMN license_other TEXT;

ALTER TABLE datasets
    ADD COLUMN long_description_md TEXT NOT NULL DEFAULT '';

ALTER TABLE datasets
    ADD COLUMN source_url TEXT;

ALTER TABLE datasets
    ADD COLUMN category_id TEXT
    REFERENCES categories (id) ON DELETE RESTRICT;

ALTER TABLE datasets
    ADD COLUMN data_kind TEXT
    CHECK (
        data_kind IS NULL OR
        data_kind IN ('tabular', 'text', 'image', 'geo')
    );

ALTER TABLE datasets
    ADD COLUMN cover_image_key TEXT;

ALTER TABLE datasets
    ADD COLUMN personal_data_legal_basis_confirmed
    BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE datasets
    ADD COLUMN personal_data_confirmation_at TIMESTAMPTZ;

CREATE INDEX datasets_category_live
    ON datasets (category_id)
    WHERE deleted_at IS NULL;

-- --------------------------------------------------------------------------
-- Tags
-- --------------------------------------------------------------------------

CREATE TABLE tags (
    name TEXT PRIMARY KEY,

    CONSTRAINT tags_name_length
        CHECK (length(trim(name)) BETWEEN 1 AND 30)
);

CREATE TABLE dataset_tags (
    dataset_id  TEXT NOT NULL REFERENCES datasets (id) ON DELETE CASCADE,
    tag_name    TEXT NOT NULL REFERENCES tags (name) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL,

    PRIMARY KEY (dataset_id, tag_name)
);

CREATE INDEX dataset_tags_tag
    ON dataset_tags (tag_name);