
"""Dataset metadata schema, constraints and migration compatibility.

SQLite and PostgreSQL.
"""

import shutil
import tempfile
from pathlib import Path

import pytest

from app.db import IntegrityError
from app.db.migrate import MIGRATIONS_DIR, migrate
from dbsupport import BACKENDS, NOW, add_dataset, add_user, database


# ---------------------------------------------------------------------------
# Migration defaults and existing data
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("backend", BACKENDS)
def test_metadata_migration_preserves_existing_datasets(backend):
    """Existing datasets receive safe defaults for the new metadata fields."""

    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "owner")
            add_dataset(tx, "legacy", "owner")

            row = tx.one(
                """
                SELECT
                    license,
                    license_other,
                    long_description_md,
                    source_url,
                    category_id,
                    data_kind,
                    cover_image_key,
                    personal_data_legal_basis_confirmed,
                    personal_data_confirmation_at
                FROM datasets
                WHERE id = 'legacy'
                """
            )

            categories = tx.all(
                """
                SELECT id, name, sort_order
                FROM categories
                ORDER BY sort_order
                """
            )

    assert row is not None
    assert row["license"] == "unknown"
    assert row["license_other"] is None
    assert row["long_description_md"] == ""
    assert row["source_url"] is None
    assert row["category_id"] is None
    assert row["data_kind"] is None
    assert row["cover_image_key"] is None
    assert not row["personal_data_legal_basis_confirmed"]
    assert row["personal_data_confirmation_at"] is None

    assert [category["name"] for category in categories] == [
        "Health",
        "Economics",
        "Education",
        "Sports",
        "Computer Science",
        "Other",
    ]


@pytest.mark.parametrize("backend", BACKENDS)
def test_upgrade_to_0005_preserves_existing_datasets(backend):
    """Datasets created under migration 0004 survive migration 0005."""

    with database(backend, migrated=False) as db:
        with tempfile.TemporaryDirectory() as directory:
            previous_migrations = Path(directory)

            # Prepare a migration directory containing only 0001–0004.
            old_migrations = sorted(
                MIGRATIONS_DIR.glob("000[1-4]_*.sql")
            )

            assert len(old_migrations) == 4

            for migration in old_migrations:
                shutil.copy2(
                    migration,
                    previous_migrations / migration.name,
                )

            # Build the database using the original schema.
            applied = migrate(
                db,
                directory=previous_migrations,
                now=NOW,
            )

            assert applied == [
                "0001",
                "0002",
                "0003",
                "0004",
            ]

            # Create a dataset before migration 0005 exists.
            with db.transaction() as tx:
                add_user(tx, "legacy-owner")

                add_dataset(
                    tx,
                    "legacy-dataset",
                    "legacy-owner",
                    visibility="public",
                    title="Existing research dataset",
                    description="Created before migration 0005",
                )

            # Apply migration 0005 to the existing database.
            applied = migrate(db, now=NOW)

            assert applied == ["0005"]

            with db.transaction() as tx:
                row = tx.one(
                    """
                    SELECT
                        title,
                        description,
                        visibility,
                        license,
                        long_description_md,
                        personal_data_legal_basis_confirmed,
                        personal_data_confirmation_at
                    FROM datasets
                    WHERE id = 'legacy-dataset'
                    """
                )

    assert row is not None
    assert row["title"] == "Existing research dataset"
    assert row["description"] == "Created before migration 0005"
    assert row["visibility"] == "public"
    assert row["license"] == "unknown"
    assert row["long_description_md"] == ""
    assert not row["personal_data_legal_basis_confirmed"]
    assert row["personal_data_confirmation_at"] is None


# ---------------------------------------------------------------------------
# License constraints
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("backend", BACKENDS)
def test_dataset_license_accepts_only_supported_values(backend):
    """Only licenses defined by the schema are accepted."""

    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "owner")
            add_dataset(tx, "dataset", "owner")

        supported_licenses = (
            "cc0",
            "cc_by_4_0",
            "cc_by_sa_4_0",
            "cc_by_nc_4_0",
            "odbl",
            "mit",
            "other",
            "unknown",
        )

        for license_value in supported_licenses:
            with db.transaction() as tx:
                tx.execute(
                    """
                    UPDATE datasets
                    SET license = :license
                    WHERE id = 'dataset'
                    """,
                    {"license": license_value},
                )

        with pytest.raises(IntegrityError):
            with db.transaction() as tx:
                tx.execute(
                    """
                    UPDATE datasets
                    SET license = 'invalid'
                    WHERE id = 'dataset'
                    """
                )


# ---------------------------------------------------------------------------
# Data kind constraints
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("backend", BACKENDS)
def test_dataset_kind_accepts_supported_values(backend):
    """Data kind can be unset or one of the supported classifications."""

    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "owner")
            add_dataset(tx, "dataset", "owner")

        supported_kinds = (
            "tabular",
            "text",
            "image",
            "geo",
            None,
        )

        for kind in supported_kinds:
            with db.transaction() as tx:
                tx.execute(
                    """
                    UPDATE datasets
                    SET data_kind = :kind
                    WHERE id = 'dataset'
                    """,
                    {"kind": kind},
                )

        with pytest.raises(IntegrityError):
            with db.transaction() as tx:
                tx.execute(
                    """
                    UPDATE datasets
                    SET data_kind = 'unknown'
                    WHERE id = 'dataset'
                    """
                )


# ---------------------------------------------------------------------------
# Categories and tags
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("backend", BACKENDS)
def test_categories_and_dataset_tags_are_related_correctly(backend):
    """Datasets can reference categories and normalized tags."""

    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "owner")
            add_dataset(tx, "dataset", "owner")

            tx.execute(
                """
                UPDATE datasets
                SET category_id = 'health'
                WHERE id = 'dataset'
                """
            )

            tx.execute(
                """
                INSERT INTO tags (name)
                VALUES ('climate')
                """
            )

            tx.execute(
                """
                INSERT INTO dataset_tags (
                    dataset_id,
                    tag_name,
                    created_at
                )
                VALUES ('dataset', 'climate', :now)
                """,
                {"now": NOW},
            )

            category_id = tx.scalar(
                """
                SELECT category_id
                FROM datasets
                WHERE id = 'dataset'
                """
            )

            tag_count = tx.scalar(
                """
                SELECT count(*)
                FROM dataset_tags
                WHERE dataset_id = 'dataset'
                """
            )

        assert category_id == "health"
        assert tag_count == 1

        # The same tag cannot be attached twice to one dataset.
        with pytest.raises(IntegrityError):
            with db.transaction() as tx:
                tx.execute(
                    """
                    INSERT INTO dataset_tags (
                        dataset_id,
                        tag_name,
                        created_at
                    )
                    VALUES ('dataset', 'climate', :now)
                    """,
                    {"now": NOW},
                )


# ---------------------------------------------------------------------------
# Cascading deletion
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("backend", BACKENDS)
def test_dataset_tags_are_removed_when_the_dataset_is_deleted(backend):
    """Dataset deletion removes its tag relationships automatically."""

    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "owner")
            add_dataset(tx, "dataset", "owner")

            tx.execute(
                """
                INSERT INTO tags (name)
                VALUES ('research')
                """
            )

            tx.execute(
                """
                INSERT INTO dataset_tags (
                    dataset_id,
                    tag_name,
                    created_at
                )
                VALUES ('dataset', 'research', :now)
                """,
                {"now": NOW},
            )

        with db.transaction() as tx:
            tx.execute(
                """
                DELETE FROM datasets
                WHERE id = 'dataset'
                """
            )

            remaining = tx.scalar(
                """
                SELECT count(*)
                FROM dataset_tags
                WHERE dataset_id = 'dataset'
                """
            )

        assert remaining == 0