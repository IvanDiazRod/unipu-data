"""Connections, transactions, parameters, datetimes, locks and integrity errors, on SQLite and PostgreSQL."""
import threading
import time
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum

import pytest
from dbsupport import BACKENDS, database

from app.db import Database, DatabaseError, IntegrityError, parse_database_url, to_pyformat
from app.db.connection import ADMIN_SET_LOCK_KEY, MIGRATION_LOCK_KEY, sqlite_datetime, to_datetime


# ---------------------------------------------------------------- URLs
@pytest.mark.parametrize("url, dialect, target", [
    ("postgresql://u:p@host:5432/db", "postgresql", "postgresql://u:p@host:5432/db"),
    ("postgresql+psycopg://u:p@host/db", "postgresql", "postgresql://u:p@host/db"),
    ("sqlite:///:memory:", "sqlite", ":memory:"),
    ("sqlite:////tmp/data.db", "sqlite", "/tmp/data.db"),
    ("sqlite:///relative.db", "sqlite", "relative.db"),
])
def test_database_urls(url, dialect, target):
    parsed = parse_database_url(url)
    assert (parsed.dialect, parsed.target) == (dialect, target)


@pytest.mark.parametrize("url", ["", "mysql://u@h/db", "postgres://u@h/db", "sqlite://", "sqlite:///", "http://x", "db.sqlite"])
def test_unsupported_database_urls(url):
    with pytest.raises(DatabaseError):
        parse_database_url(url)


def test_the_schema_name_is_checked_because_it_goes_into_sql():
    with pytest.raises(DatabaseError):
        Database("postgresql://u@h/db", schema="x; DROP TABLE users")


# ---------------------------------------------------------------- to_pyformat
@pytest.mark.parametrize("sql, expected", [
    ("SELECT :a", "SELECT %(a)s"),
    ("SELECT :a, :b_2 WHERE x = :a", "SELECT %(a)s, %(b_2)s WHERE x = %(a)s"),
    ("SELECT x::int, y::text", "SELECT x::int, y::text"),
    ("SELECT x::int WHERE y = :v", "SELECT x::int WHERE y = %(v)s"),
    ("SELECT ':not_a_param'", "SELECT ':not_a_param'"),
    ("SELECT 'it''s :x'", "SELECT 'it''s :x'"),
    ('SELECT "col:name"', 'SELECT "col:name"'),
    ("SELECT '12:30:00'", "SELECT '12:30:00'"),
    ("WHERE note LIKE '50%'", "WHERE note LIKE '50%%'"),
    ("WHERE note LIKE :pattern", "WHERE note LIKE %(pattern)s"),
    ("SELECT 1 -- a :comment with %\nWHERE a = :a", "SELECT 1 -- a :comment with %%\nWHERE a = %(a)s"),
    ("SELECT 5 % 2", "SELECT 5 %% 2"),
    ("a=:a", "a=%(a)s"), (":only", "%(only)s"), ("no parameters", "no parameters"), ("", ""),
])
def test_to_pyformat(sql, expected):
    assert to_pyformat(sql) == expected


# ---------------------------------------------------------------- datetimes
def test_sqlite_datetimes_are_fixed_width_utc_so_text_order_is_time_order():
    early = datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)
    late = datetime(2027, 1, 2, 3, 4, 5, 1, tzinfo=UTC)
    zagreb = datetime(2027, 1, 2, 4, 4, 5, tzinfo=timezone(timedelta(hours=1)))        # the same instant as `early`
    assert sqlite_datetime(early) == "2027-01-02T03:04:05.000000+00:00" == sqlite_datetime(zagreb)
    assert len(sqlite_datetime(early)) == len(sqlite_datetime(late)) and sqlite_datetime(early) < sqlite_datetime(late)


def test_naive_datetimes_are_refused():
    with pytest.raises(ValueError):
        sqlite_datetime(datetime(2027, 1, 1))


def test_to_datetime_reads_both_kinds():
    moment = datetime(2027, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)
    assert to_datetime(moment) == moment and to_datetime(sqlite_datetime(moment)) == moment and to_datetime(None) is None


# ---------------------------------------------------------------- statements and values
@pytest.mark.parametrize("backend", BACKENDS)
def test_values_go_in_and_come_out(backend):
    class Color(StrEnum):
        RED = "red"

    moment = datetime(2027, 6, 7, 8, 9, 10, 123456, tzinfo=UTC)
    with database(backend, migrated=False) as db, db.transaction() as tx:
        tx.execute("CREATE TABLE t (id TEXT PRIMARY KEY, n BIGINT, flag BOOLEAN, at TIMESTAMPTZ, label TEXT, note TEXT)")
        changed = tx.execute("INSERT INTO t VALUES (:id, :n, :flag, :at, :label, :note)",
                             {"id": "a", "n": 2**40, "flag": True, "at": moment, "label": Color.RED, "note": None})
        row = tx.one("SELECT * FROM t WHERE id = :id", {"id": "a"})
    assert changed == 1
    assert row["n"] == 2**40 and bool(row["flag"]) is True and row["label"] == "red" and row["note"] is None
    assert to_datetime(row["at"]) == moment


@pytest.mark.parametrize("backend", BACKENDS)
def test_all_one_scalar_and_rowcounts(backend):
    with database(backend, migrated=False) as db, db.transaction() as tx:
        tx.execute("CREATE TABLE t (id TEXT PRIMARY KEY, n INTEGER)")
        for i in range(5):
            tx.execute("INSERT INTO t VALUES (:id, :n)", {"id": f"r{i}", "n": i})
        assert [r["n"] for r in tx.all("SELECT * FROM t ORDER BY n")] == [0, 1, 2, 3, 4]
        assert tx.one("SELECT * FROM t WHERE n = :n", {"n": 3}) == {"id": "r3", "n": 3}
        assert tx.one("SELECT * FROM t WHERE n = :n", {"n": 99}) is None
        assert tx.scalar("SELECT count(*) FROM t") == 5 and tx.scalar("SELECT n FROM t WHERE n = 99") is None
        assert tx.execute("UPDATE t SET n = n + 10 WHERE n < :limit", {"limit": 3}) == 3
        assert tx.execute("DELETE FROM t WHERE n = -1") == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_percent_signs_and_casts_survive_the_conversion(backend):
    with database(backend, migrated=False) as db, db.transaction() as tx:
        tx.execute("CREATE TABLE t (id TEXT PRIMARY KEY, note TEXT)")
        tx.execute("INSERT INTO t VALUES ('a', 'about 50% of :x'), ('b', 'other')")
        assert tx.scalar("SELECT id FROM t WHERE note LIKE '%50%'") == "a"          # a literal % in the SQL text
        assert tx.scalar("SELECT note FROM t WHERE note LIKE :p", {"p": "about 50%"}) == "about 50% of :x"
        assert tx.scalar("SELECT 7 % 4") == 3


# ---------------------------------------------------------------- transactions
@pytest.mark.parametrize("backend", BACKENDS)
def test_commit_and_rollback(backend):
    with database(backend, migrated=False) as db:
        with db.transaction() as tx:
            tx.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
            tx.execute("INSERT INTO t VALUES ('kept')")
        with pytest.raises(RuntimeError):
            with db.transaction() as tx:
                tx.execute("INSERT INTO t VALUES ('lost')")
                raise RuntimeError("boom")
        with db.transaction() as tx:
            assert [r["id"] for r in tx.all("SELECT id FROM t")] == ["kept"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_savepoint_undoes_only_its_own_work_and_lets_the_transaction_go_on(backend):
    with database(backend, migrated=False) as db, db.transaction() as tx:
        tx.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        tx.execute("INSERT INTO t VALUES ('a')")
        with pytest.raises(IntegrityError):
            with tx.savepoint():
                tx.execute("INSERT INTO t VALUES ('b')")
                tx.execute("INSERT INTO t VALUES ('a')")                  # unique violation
        tx.execute("INSERT INTO t VALUES ('c')")                          # in PostgreSQL this fails without the savepoint
        with tx.savepoint():
            tx.execute("INSERT INTO t VALUES ('d')")
        assert [r["id"] for r in tx.all("SELECT id FROM t ORDER BY id")] == ["a", "c", "d"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_nested_savepoints(backend):
    with database(backend, migrated=False) as db, db.transaction() as tx:
        tx.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        with tx.savepoint():
            tx.execute("INSERT INTO t VALUES ('outer')")
            with pytest.raises(RuntimeError):
                with tx.savepoint():
                    tx.execute("INSERT INTO t VALUES ('inner')")
                    raise RuntimeError("undo the inner one")
        assert [r["id"] for r in tx.all("SELECT id FROM t")] == ["outer"]


# ---------------------------------------------------------------- integrity errors are one class
@pytest.mark.parametrize("backend", BACKENDS)
def test_every_kind_of_constraint_violation_is_an_integrity_error(backend):
    with database(backend, migrated=False) as db:
        with db.transaction() as tx:
            tx.execute("CREATE TABLE parent (id TEXT PRIMARY KEY)")
            tx.execute("CREATE TABLE child (id TEXT PRIMARY KEY, parent_id TEXT REFERENCES parent (id), "
                       "n INTEGER NOT NULL CHECK (n >= 0))")
            tx.execute("INSERT INTO parent VALUES ('p')")
            tx.execute("INSERT INTO child VALUES ('c', 'p', 1)")
        for statement in ("INSERT INTO child VALUES ('c', 'p', 1)",         # primary key
                          "INSERT INTO child VALUES ('d', 'missing', 1)",     # foreign key
                          "INSERT INTO child VALUES ('e', 'p', -1)",          # check
                          "INSERT INTO child VALUES ('f', 'p', NULL)"):       # not null
            with pytest.raises(IntegrityError):
                with db.transaction() as tx:
                    tx.execute(statement)
        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM child") == 1


def test_a_non_integrity_error_keeps_its_own_type():
    with database("sqlite", migrated=False) as db:
        with pytest.raises(Exception) as error:
            with db.transaction() as tx:
                tx.execute("SELECT * FROM no_such_table")
        assert not isinstance(error.value, IntegrityError)


# ---------------------------------------------------------------- locks
@pytest.mark.parametrize("backend", BACKENDS)
def test_transactions_with_the_same_lock_key_never_overlap(backend):
    """Read, wait, write: without the lock the threads would overwrite each other's work."""
    with database(backend, migrated=False) as db:
        with db.transaction() as tx:
            tx.execute("CREATE TABLE counter (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)")
            tx.execute("INSERT INTO counter VALUES (1, 0)")

        def increment():
            with db.transaction(lock_key=ADMIN_SET_LOCK_KEY) as tx:
                n = tx.scalar("SELECT n FROM counter WHERE id = 1")
                time.sleep(0.01)
                tx.execute("UPDATE counter SET n = :n WHERE id = 1", {"n": n + 1})

        threads = [threading.Thread(target=increment) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        with db.transaction() as tx:
            assert tx.scalar("SELECT n FROM counter WHERE id = 1") == 8


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_second_locked_transaction_sees_what_the_first_committed(backend):
    with database(backend, migrated=False) as db:
        with db.transaction() as tx:
            tx.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        entered, release = threading.Event(), threading.Event()
        seen = []

        def first():
            with db.transaction(lock_key=ADMIN_SET_LOCK_KEY) as tx:
                tx.execute("INSERT INTO t VALUES ('from-first')")
                entered.set()
                release.wait(5)

        def second():
            entered.wait(5)
            with db.transaction(lock_key=ADMIN_SET_LOCK_KEY) as tx:
                seen.extend(r["id"] for r in tx.all("SELECT id FROM t"))

        a, b = threading.Thread(target=first), threading.Thread(target=second)
        a.start()
        b.start()
        time.sleep(0.2)                                            # the second one is now waiting for the lock
        assert seen == []
        release.set()
        a.join()
        b.join()
        assert seen == ["from-first"]


def test_the_two_lock_keys_are_different():
    assert ADMIN_SET_LOCK_KEY != MIGRATION_LOCK_KEY


# ---------------------------------------------------------------- SQLite specifics
def test_foreign_keys_are_enforced_in_sqlite():
    with database("sqlite", migrated=True) as db:
        with pytest.raises(IntegrityError):
            with db.transaction() as tx:
                tx.execute("INSERT INTO datasets (id, owner_id, slug, title, visibility, created_at, updated_at) "
                           "VALUES ('d', 'nobody', 's', 't', 'public', :n, :n)", {"n": datetime(2027, 1, 1, tzinfo=UTC)})


def test_an_in_memory_database_keeps_its_data_between_transactions():
    db = Database("sqlite:///:memory:")
    with db.transaction() as tx:
        tx.execute("CREATE TABLE t (id TEXT)")
        tx.execute("INSERT INTO t VALUES ('x')")
    with db.transaction() as tx:
        assert tx.scalar("SELECT id FROM t") == "x"
    db.close()


def test_postgresql_without_the_driver_gives_a_clear_message():
    try:
        import psycopg  # noqa: F401
    except ImportError:
        with pytest.raises(DatabaseError) as error:
            with Database("postgresql://u:p@localhost/db").transaction():
                pass
        assert "psycopg" in str(error.value)
    else:
        pytest.skip("psycopg is installed: this checks the case where it is not")


def test_a_read_then_write_transaction_on_sqlite_must_ask_to_be_a_writer():
    """Without write=True two deferred transactions that read and then write can fail with 'database is locked'; with it they
    simply take turns. (PostgreSQL does not need this, so the test is SQLite only.)"""
    with database("sqlite", migrated=False) as db:
        with db.transaction() as tx:
            tx.execute("CREATE TABLE counter (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)")
            tx.execute("INSERT INTO counter VALUES (1, 0)")

        def increment():
            with db.transaction(write=True) as tx:
                n = tx.scalar("SELECT n FROM counter WHERE id = 1")
                time.sleep(0.005)
                tx.execute("UPDATE counter SET n = :n WHERE id = 1", {"n": n + 1})

        threads = [threading.Thread(target=increment) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        with db.transaction() as tx:
            assert tx.scalar("SELECT n FROM counter WHERE id = 1") == 10
