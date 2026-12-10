"""Connections, transactions and the few differences between PostgreSQL and SQLite, in one place.

Everything above this module writes SQL with `:name` parameters and `TIMESTAMPTZ`/`BOOLEAN`/`TEXT`/`BIGINT` columns and
does not care which database it runs on. What differs is handled here:

* parameter style (`:name` for SQLite, `%(name)s` for psycopg: `to_pyformat`);
* datetimes (aware datetimes go in; SQLite stores them as fixed-width UTC text, so text order is time order);
* locking (PostgreSQL: a transaction-level advisory lock; SQLite: `BEGIN IMMEDIATE`, which locks the whole database);
* integrity errors (one `IntegrityError` whatever the driver).

Transactions are explicit (`BEGIN`/`COMMIT`/`ROLLBACK` on a connection in autocommit mode), so both drivers behave alike.
A connection is opened per transaction: simple and correct. A connection pool is a later optimisation.
"""
from __future__ import annotations

import enum
import re
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

POSTGRESQL, SQLITE = "postgresql", "sqlite"

# Locks that serialise a whole kind of transaction (PostgreSQL advisory lock keys).
ADMIN_SET_LOCK_KEY = 0x554E4950_5501        # everything that counts or changes administrators (see app.accounts.roles)
MIGRATION_LOCK_KEY = 0x554E4950_5502        # applying migrations: two containers starting together must not both do it


class DatabaseError(Exception):
    """A database problem that is not the caller's fault (bad URL, driver missing, connection failed)."""


class IntegrityError(DatabaseError):
    """A constraint was violated (unique, foreign key, check). The same class for every driver."""


@dataclass(frozen=True)
class DatabaseUrl:
    dialect: str
    target: str            # a file name or ":memory:" for SQLite; a libpq connection URL for PostgreSQL


def parse_database_url(url: str) -> DatabaseUrl:
    """`postgresql://...`, `postgresql+psycopg://...`, `sqlite:///path/to.db` or `sqlite:///:memory:`."""
    if url.startswith(("postgresql://", "postgresql+psycopg://")):
        return DatabaseUrl(POSTGRESQL, "postgresql://" + url.split("://", 1)[1])
    if url.startswith("sqlite:///"):
        target = url[len("sqlite:///"):]
        if not target:
            raise DatabaseError("The SQLite URL has no file name (use sqlite:///:memory: for a temporary database).")
        return DatabaseUrl(SQLITE, target)
    raise DatabaseError("The database URL must start with postgresql:// (or postgresql+psycopg://) or sqlite:///.")


# ======================================================================================
# SQL text and values
# ======================================================================================

_PARAM = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")


def to_pyformat(sql: str) -> str:
    """`:name` to `%(name)s` for psycopg, leaving `::casts`, quoted text and comments alone, and doubling every other `%`."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):                                   # quoted text or identifier: copy it whole
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:         # a doubled quote inside
                        j += 2
                        continue
                    break
                j += 1
            out.append(sql[i:j + 1].replace("%", "%%"))
            i = j + 1
        elif sql.startswith("--", i):                          # line comment
            j = sql.find("\n", i)
            j = n if j == -1 else j
            out.append(sql[i:j].replace("%", "%%"))
            i = j
        elif sql.startswith("::", i):
            out.append("::")
            i += 2
        elif ch == ":" and (m := _PARAM.match(sql, i)):
            out.append(f"%({m.group(1)})s")
            i = m.end()
        elif ch == "%":
            out.append("%%")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def sqlite_datetime(value: datetime) -> str:
    """Fixed width, always UTC: 2027-03-01T12:00:00.000000+00:00, so that text comparison is time comparison."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetimes stored in the database must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def to_datetime(value: Any) -> datetime | None:
    """A datetime read from either database (SQLite gives text, psycopg gives datetime)."""
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def _plain(value: Any, dialect: str) -> Any:
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, datetime) and dialect == SQLITE:
        return sqlite_datetime(value)
    return value


# ======================================================================================
# A transaction
# ======================================================================================


class Tx:
    """One open transaction. Obtain it from `Database.transaction()`."""

    def __init__(self, connection: Any, dialect: str) -> None:
        self._connection = connection
        self.dialect = dialect
        self._savepoints = 0

    def _run(self, sql: str, params: Mapping[str, Any] | None):
        values = {k: _plain(v, self.dialect) for k, v in (params or {}).items()}
        try:
            if self.dialect == POSTGRESQL:
                return self._connection.execute(to_pyformat(sql), values)
            return self._connection.execute(sql, values)
        except sqlite3.IntegrityError as error:
            raise IntegrityError(str(error)) from error
        except Exception as error:
            if type(error).__module__.startswith("psycopg") and type(error).__name__ in (
                    "IntegrityError", "UniqueViolation", "ForeignKeyViolation", "CheckViolation", "NotNullViolation"):
                raise IntegrityError(str(error)) from error
            raise

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> int:
        """Run a statement; returns the number of rows it changed."""
        cursor = self._run(sql, params)
        return max(cursor.rowcount, 0)

    def all(self, sql: str, params: Mapping[str, Any] | None = None) -> list[dict]:
        return [dict(row) for row in self._run(sql, params).fetchall()]

    def one(self, sql: str, params: Mapping[str, Any] | None = None) -> dict | None:
        row = self._run(sql, params).fetchone()
        return None if row is None else dict(row)

    def scalar(self, sql: str, params: Mapping[str, Any] | None = None) -> Any:
        row = self._run(sql, params).fetchone()
        return None if row is None else next(iter(dict(row).values()))

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        """A nested transaction. Needed because in PostgreSQL a failed statement aborts the whole transaction
        unless it ran inside a savepoint that is then rolled back."""
        self._savepoints += 1
        name = f"sp_{self._savepoints}"
        self._connection.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            self._connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
            self._connection.execute(f"RELEASE SAVEPOINT {name}")
            raise
        else:
            self._connection.execute(f"RELEASE SAVEPOINT {name}")


# ======================================================================================
# The database
# ======================================================================================


class Database:
    """Opens connections to PostgreSQL or SQLite and hands out transactions.

    `schema` (PostgreSQL only) sets the search path, which lets every test run in its own schema.
    A `sqlite:///:memory:` database lives in one shared connection and cannot be used from several threads at once;
    use a file for that.
    """

    def __init__(self, url: str, schema: str | None = None, timeout: float = 30.0) -> None:
        self.url = parse_database_url(url)
        self.dialect = self.url.dialect
        self.schema = schema
        self.timeout = timeout
        self._shared = None
        self._shared_lock = threading.RLock()
        if schema is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
            raise DatabaseError("invalid schema name")

    # ---------------------------------------------------------------- connections
    def _open(self):
        if self.dialect == SQLITE:
            connection = sqlite3.connect(self.url.target, timeout=self.timeout, isolation_level=None,
                                         check_same_thread=False)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise DatabaseError("The 'psycopg' package is needed for PostgreSQL: pip install \"psycopg[binary]\"") from error
        options = f"-c search_path={self.schema}" if self.schema else None
        try:
            return psycopg.connect(self.url.target, autocommit=True, row_factory=dict_row,
                                   connect_timeout=int(self.timeout), options=options)
        except psycopg.OperationalError as error:
            raise DatabaseError("Could not connect to the database.") from error

    def _acquire(self):
        if self.dialect == SQLITE and self.url.target == ":memory:":
            with self._shared_lock:
                if self._shared is None:
                    self._shared = self._open()
                return self._shared
        return self._open()

    def _release(self, connection) -> None:
        if connection is not self._shared:
            connection.close()

    # ---------------------------------------------------------------- transactions
    @contextmanager
    def transaction(self, lock_key: int | None = None, write: bool = False) -> Iterator[Tx]:
        """BEGIN ... COMMIT, or ROLLBACK if the block raises.

        With a `lock_key` (ADMIN_SET_LOCK_KEY, MIGRATION_LOCK_KEY) the transaction first takes that lock: a PostgreSQL
        advisory lock released when the transaction ends, or SQLite's `BEGIN IMMEDIATE` (one writer at a time). Two
        transactions with the same key never run at the same time, and the second one sees what the first committed.

        `write=True` says "this transaction reads and then writes". PostgreSQL does not need to be told. SQLite does: two
        deferred transactions that read first and then write can fail with "database is locked" (it refuses to wait, because
        waiting could deadlock), so with `write=True` it starts the transaction as a writer and the others wait their turn.
        """
        if self.dialect == SQLITE and self.url.target == ":memory:":
            self._shared_lock.acquire()               # one connection, so one transaction at a time
        connection = self._acquire()
        tx = Tx(connection, self.dialect)
        try:
            connection.execute("BEGIN IMMEDIATE" if (self.dialect == SQLITE and (lock_key is not None or write)) else "BEGIN")
            if lock_key is not None and self.dialect == POSTGRESQL:
                connection.execute("SELECT pg_advisory_xact_lock(%(key)s)", {"key": lock_key})
            try:
                yield tx
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            else:
                connection.execute("COMMIT")
        finally:
            self._release(connection)
            if self.dialect == SQLITE and self.url.target == ":memory:":
                self._shared_lock.release()

    def close(self) -> None:
        if self._shared is not None:
            self._shared.close()
            self._shared = None
