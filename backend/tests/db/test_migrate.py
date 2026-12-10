"""Migrations: ordering, checksums, atomicity, concurrency; and the constraints of the real schema. SQLite and PostgreSQL."""

import tempfile
import threading

from datetime import UTC, datetime
from pathlib import Path

import pytest

from dbsupport import BACKENDS, NOW, add_dataset, add_user, database

from app.db import Database, IntegrityError

from app.db.migrate import (
    MIGRATIONS_DIR,
    MigrationError,
    load_migrations,
    migrate,
    split_statements,
    status,
)


def folder(files):
    """Create a temporary folder with files written as exact UTF-8 bytes.

    Using write_bytes preserves the requested line endings (LF or CRLF)
    on Windows as well as on POSIX systems.
    """
    directory = tempfile.TemporaryDirectory()

    for name, text in files.items():
        (Path(directory.name) / name).write_bytes(text.encode("utf-8"))

    return directory


# ---------------------------------------------------------------- splitting

@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT 1; SELECT 2;", ["SELECT 1", "SELECT 2"]),
        ("SELECT 1", ["SELECT 1"]),
        ("", []),
        (" ; ;; ", []),
        (
            "INSERT INTO t VALUES ('a;b'); SELECT 2",
            ["INSERT INTO t VALUES ('a;b')", "SELECT 2"],
        ),
        (
            "INSERT INTO t VALUES ('it''s; fine'); SELECT 2",
            ["INSERT INTO t VALUES ('it''s; fine')", "SELECT 2"],
        ),
        (
            'SELECT "odd;name"; SELECT 2',
            ['SELECT "odd;name"', "SELECT 2"],
        ),
        (
            "-- a comment; with a semicolon\nSELECT 1;",
            ["-- a comment; with a semicolon\nSELECT 1"],
        ),
        ("SELECT 1; -- trailing; comment\n", ["SELECT 1"]),
        ("-- only a comment\n", []),
        (
            "CREATE TABLE a (x INT);\n\n-- next\nCREATE TABLE b (y INT);",
            ["CREATE TABLE a (x INT)", "-- next\nCREATE TABLE b (y INT)"],
        ),
    ],
)
def test_split_statements(sql, expected):
    assert split_statements(sql) == expected


# ---------------------------------------------------------------- the real migration files

def test_the_real_migrations_are_well_formed():
    migrations = load_migrations()

    assert [m.version for m in migrations][:2] == ["0001", "0002"]
    assert len({m.checksum for m in migrations}) == len(migrations)

    for migration in migrations:
        assert split_statements(migration.sql), migration.name

        code = "\n".join(
            line.split("--")[0] for line in migration.sql.splitlines()
        ).upper()

        assert "CURRENT_TIMESTAMP" not in code, (
            "timestamps are written by the application, never by a default"
        )


def test_real_migrations_stay_inside_the_portable_subset():
    """Both PostgreSQL and SQLite must run these files: no engine specific syntax."""
    forbidden = [
        "SERIAL",
        "GENERATED",
        "JSONB",
        "CITEXT",
        "UUID",
        "ILIKE",
        "::",
        "$$",
        "AUTOINCREMENT",
        "PRAGMA",
        "ENUM",
    ]

    for migration in load_migrations():
        text = "\n".join(
            line.split("--")[0] for line in migration.sql.splitlines()
        ).upper()

        for word in forbidden:
            assert word not in text, (
                f"{migration.name} uses {word}, which is not portable"
            )


def test_checksums_ignore_line_ending_differences():
    with (
        folder({"0001_a.sql": "CREATE TABLE a (x INT);\n"}) as d,
        folder({"0001_a.sql": "CREATE TABLE a (x INT);\r\n"}) as e,
    ):
        assert (
            load_migrations(Path(d))[0].checksum
            == load_migrations(Path(e))[0].checksum
        )


def test_the_migration_files_are_part_of_the_package_data():
    import tomllib

    data = tomllib.loads(
        (
            Path(__file__).resolve().parents[2] / "pyproject.toml"
        ).read_text(encoding="utf-8")
    )

    assert "db/migrations/*.sql" in data["tool"]["setuptools"]["package-data"]["app"]
    assert MIGRATIONS_DIR.is_dir() and list(MIGRATIONS_DIR.glob("*.sql"))


# ---------------------------------------------------------------- file rules

@pytest.mark.parametrize(
    "files",
    [
        {
            "0001_a.sql": "SELECT 1",
            "0003_c.sql": "SELECT 1",
        },  # a gap
        {
            "0002_a.sql": "SELECT 1",
        },  # does not start at 0001
        {
            "0001_a.sql": "SELECT 1",
            "0001_b.sql": "SELECT 1",
        },  # a repeated number
    ],
)
def test_numbering_must_be_consecutive(files):
    with folder(files) as d:
        with pytest.raises(MigrationError) as error:
            load_migrations(Path(d))

    assert "without gaps" in str(error.value)


@pytest.mark.parametrize(
    "name",
    [
        "create_users.sql",
        "1_a.sql",
        "0001-a.sql",
        "0001_A.sql",
        "0001_.sql",
    ],
)
def test_file_names_must_follow_the_pattern(name):
    with folder({name: "SELECT 1"}) as d:
        with pytest.raises(MigrationError):
            load_migrations(Path(d))


# ---------------------------------------------------------------- applying

@pytest.mark.parametrize("backend", BACKENDS)
def test_all_migrations_apply_once_and_are_recorded(backend):
    with database(backend, migrated=False) as db:
        expected = [m.version for m in load_migrations()]

        assert migrate(db, now=NOW) == expected
        assert migrate(db, now=NOW) == []
        assert all(item.applied for item in status(db))

        with db.transaction() as tx:
            rows = tx.all(
                "SELECT version, name, checksum FROM schema_migrations ORDER BY version"
            )

        assert [r["version"] for r in rows] == expected
        assert all(len(r["checksum"]) == 64 for r in rows)


@pytest.mark.parametrize("backend", BACKENDS)
def test_status_shows_what_is_pending(backend):
    with (
        database(backend, migrated=False) as db,
        folder(
            {
                "0001_a.sql": "CREATE TABLE a (x INT);",
                "0002_b.sql": "CREATE TABLE b (x INT);",
            }
        ) as d,
    ):
        directory = Path(d)

        assert [
            (s.version, s.applied) for s in status(db, directory)
        ] == [("0001", False), ("0002", False)]

        (directory / "0002_b.sql").rename(directory / "0002_b.sql.off")

        migrate(db, directory, NOW)

        (directory / "0002_b.sql.off").rename(directory / "0002_b.sql")

        assert [
            (s.version, s.applied) for s in status(db, directory)
        ] == [("0001", True), ("0002", False)]

        assert migrate(db, directory, NOW) == ["0002"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_changed_migration_is_refused(backend):
    with (
        database(backend, migrated=False) as db,
        folder({"0001_a.sql": "CREATE TABLE a (x INT);"}) as d,
    ):
        directory = Path(d)

        migrate(db, directory, NOW)

        (directory / "0001_a.sql").write_text(
            "CREATE TABLE a (x INT, y INT);",
            encoding="utf-8",
        )

        with pytest.raises(MigrationError) as error:
            migrate(db, directory, NOW)

        assert (
            "was changed after it was applied" in str(error.value)
            and "0001" in str(error.value)
        )


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_database_ahead_of_the_files_is_refused(backend):
    with (
        database(backend, migrated=False) as db,
        folder(
            {
                "0001_a.sql": "CREATE TABLE a (x INT);",
                "0002_b.sql": "CREATE TABLE b (x INT);",
            }
        ) as d,
    ):
        migrate(db, Path(d), NOW)

        with folder({"0001_a.sql": "CREATE TABLE a (x INT);"}) as older:
            with pytest.raises(MigrationError) as error:
                migrate(db, Path(older), NOW)

        assert (
            "0002" in str(error.value)
            and "not in the migrations folder" in str(error.value)
        )


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_failing_migration_leaves_no_trace_but_keeps_the_earlier_ones(backend):
    files = {
        "0001_good.sql": "CREATE TABLE good (x INT);",
        "0002_bad.sql": (
            "CREATE TABLE half_done (x INT);\n"
            "INSERT INTO no_such_table VALUES (1);"
        ),
    }

    with database(backend, migrated=False) as db, folder(files) as d:
        with pytest.raises(Exception):
            migrate(db, Path(d), NOW)

        with db.transaction() as tx:
            versions = [
                r["version"]
                for r in tx.all("SELECT version FROM schema_migrations")
            ]

            assert versions == ["0001"]

            tx.execute("SELECT * FROM good")

            # The second migration must have left nothing behind.
            with pytest.raises(Exception):
                with tx.savepoint():
                    tx.execute("SELECT * FROM half_done")


@pytest.mark.parametrize("backend", BACKENDS)
def test_two_migrators_at_the_same_time_apply_each_migration_once(backend):
    with database(backend, migrated=False) as db:
        results, errors = [], []

        def run():
            try:
                results.append(migrate(db, now=NOW))
            except Exception as error:  # noqa: BLE001
                errors.append(error)

        threads = [
            threading.Thread(target=run)
            for _ in range(4)
        ]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        assert not errors, errors

        applied = sorted(v for batch in results for v in batch)

        # Every version must be applied exactly once overall.
        assert applied == [m.version for m in load_migrations()]


# ---------------------------------------------------------------- the schema's own rules (users)

def fails(db, action):
    with pytest.raises(IntegrityError):
        with db.transaction() as tx:
            action(tx)


@pytest.mark.parametrize("backend", BACKENDS)
def test_user_defaults(backend):
    with database(backend) as db, db.transaction() as tx:
        add_user(tx, "u1")
        row = tx.one("SELECT * FROM users WHERE id = 'u1'")

    assert (
        row["role"] == "student"
        and row["account_type"] == "domain"
        and not row["suspended"]
    )

    assert (
        row["used_bytes"] == 0
        and row["upload_allowed"]
        and not row["restricted_to_shared"]
        and row["display_name"] == ""
    )


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "columns",
    [
        {"role": "teacher"},
        {"account_type": "guest"},
        {"account_type": "temporary", "expires_at": None},
        {
            "account_type": "temporary",
            "role": "instructor",
            "expires_at": datetime(2028, 1, 1, tzinfo=UTC),
        },
        {
            "account_type": "temporary",
            "role": "admin",
            "expires_at": datetime(2028, 1, 1, tzinfo=UTC),
        },
        {"handle": "ab"},
        {"handle": "x" * 33},
        {"email": "no-at-sign"},
        {"quota_bytes": -1},
        {"used_bytes": -1},
    ],
)
def test_users_that_break_a_rule_are_refused(backend, columns):
    with database(backend) as db:
        fails(db, lambda tx: add_user(tx, "bad", **columns))


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_valid_temporary_account(backend):
    with database(backend) as db, db.transaction() as tx:
        add_user(
            tx,
            "guest",
            account_type="temporary",
            expires_at=datetime(2028, 1, 1, tzinfo=UTC),
        )

        assert (
            tx.scalar("SELECT account_type FROM users WHERE id = 'guest'")
            == "temporary"
        )


@pytest.mark.parametrize("backend", BACKENDS)
def test_email_and_handle_are_unique_ignoring_case(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            add_user(
                tx,
                "u1",
                email="Ana.Horvat@unipu.hr",
                handle="ana-horvat",
            )

        fails(
            db,
            lambda tx: add_user(
                tx,
                "u2",
                email="ana.horvat@UNIPU.hr",
                handle="other-handle",
            ),
        )

        fails(
            db,
            lambda tx: add_user(
                tx,
                "u3",
                email="other@unipu.hr",
                handle="Ana-Horvat",
            ),
        )

        with db.transaction() as tx:
            add_user(
                tx,
                "u4",
                email="other@unipu.hr",
                handle="other-handle",
            )


@pytest.mark.parametrize("backend", BACKENDS)
def test_google_subject_is_unique_but_many_users_may_have_none(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "u1", google_sub="1234")
            add_user(tx, "u2")
            add_user(tx, "u3")  # several NULLs are fine

        fails(
            db,
            lambda tx: add_user(tx, "u4", google_sub="1234"),
        )


# ---------------------------------------------------------------- datasets, shares, audit

@pytest.mark.parametrize("backend", BACKENDS)
def test_datasets_need_an_existing_owner_and_a_valid_visibility(backend):
    with database(backend) as db:
        fails(
            db,
            lambda tx: add_dataset(tx, "d1", "nobody"),
        )

        with db.transaction() as tx:
            add_user(tx, "o")

        fails(
            db,
            lambda tx: add_dataset(tx, "d1", "o", visibility="secret"),
        )

        fails(
            db,
            lambda tx: add_dataset(tx, "d2", "o", slug=""),
        )

        fails(
            db,
            lambda tx: add_dataset(tx, "d3", "o", title=""),
        )

        with db.transaction() as tx:
            add_dataset(tx, "ok", "o", "public")


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_slug_is_unique_per_owner_among_live_datasets(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "a")
            add_user(tx, "b")
            add_dataset(tx, "d1", "a", slug="Heart-Disease")

        fails(
            db,
            lambda tx: add_dataset(
                tx,
                "d2",
                "a",
                slug="heart-disease",
            ),
        )  # same owner, any case

        with db.transaction() as tx:
            add_dataset(
                tx,
                "d3",
                "b",
                slug="heart-disease",
            )  # another owner: fine

            tx.execute(
                "UPDATE datasets SET deleted_at = :n WHERE id = 'd1'",
                {"n": NOW},
            )

            add_dataset(
                tx,
                "d4",
                "a",
                slug="heart-disease",
            )  # the deleted one freed its slug


@pytest.mark.parametrize("backend", BACKENDS)
def test_shares_are_unique_and_disappear_with_their_dataset(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "owner")
            add_user(tx, "guest")
            add_dataset(tx, "d", "owner")

            tx.execute(
                "INSERT INTO dataset_shares VALUES ('d', 'guest', :n)",
                {"n": NOW},
            )

        fails(
            db,
            lambda tx: tx.execute(
                "INSERT INTO dataset_shares VALUES ('d', 'guest', :n)",
                {"n": NOW},
            ),
        )

        fails(
            db,
            lambda tx: tx.execute(
                "INSERT INTO dataset_shares VALUES ('d', 'nobody', :n)",
                {"n": NOW},
            ),
        )

        fails(
            db,
            lambda tx: tx.execute(
                "INSERT INTO dataset_shares VALUES ('nothing', 'guest', :n)",
                {"n": NOW},
            ),
        )

        with db.transaction() as tx:
            tx.execute("DELETE FROM datasets WHERE id = 'd'")
            assert tx.scalar("SELECT count(*) FROM dataset_shares") == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_audit_log_outlives_what_it_is_about(backend):
    with database(backend) as db, db.transaction() as tx:
        tx.execute(
            "INSERT INTO audit_log "
            "(id, created_at, actor_id, action, target_type, target_id) "
            "VALUES ('a1', :n, 'a-user-that-does-not-exist', "
            "'role_change', 'user', NULL)",
            {"n": NOW},
        )

        assert tx.scalar(
            "SELECT details FROM audit_log WHERE id = 'a1'"
        ) == "{}"