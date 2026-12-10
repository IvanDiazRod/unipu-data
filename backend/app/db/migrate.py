"""Plain SQL migrations: `migrations/0001_name.sql`, `0002_name.sql`, ... applied in order, each in its own transaction.

* The applied versions and a checksum of each file are kept in `schema_migrations`. A file that is edited after it was
  applied is an error (write a new migration instead), so a database never silently differs from the files.
* Two containers starting together are safe: each migration is applied under a lock (PostgreSQL advisory lock, SQLite
  `BEGIN IMMEDIATE`), and the applied list is read again inside it.
* The files are portable SQL (PostgreSQL and SQLite). They can also be run by Alembic with `op.execute(...)` if the
  project ever moves to it.

Run:  python -m app.db.migrate            apply what is pending
      python -m app.db.migrate --status   show what is applied and what is pending
"""
from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .connection import MIGRATION_LOCK_KEY, Database

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_FILE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


class MigrationError(Exception):
    pass


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    sql: str
    checksum: str


@dataclass(frozen=True)
class MigrationStatus:
    version: str
    name: str
    applied: bool


def split_statements(sql: str) -> list[str]:
    """Split a script into statements at `;`, ignoring semicolons inside quotes and comments. Comment-only parts are dropped."""
    statements: list[str] = []
    current: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            current.append(sql[i:j + 1])
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j == -1 else j
            current.append(sql[i:j])
            i = j
        elif ch == ";":
            statements.append("".join(current).strip())
            current = []
            i += 1
        else:
            current.append(ch)
            i += 1
    statements.append("".join(current).strip())
    return [s for s in statements if re.sub(r"--[^\n]*", "", s).strip()]


def load_migrations(directory: Path | None = None) -> list[Migration]:
    """The migration files in order. Names must be `NNNN_words.sql` and the numbers consecutive from 0001."""
    directory = directory or MIGRATIONS_DIR
    found = []
    for path in sorted(directory.glob("*.sql")):
        match = _FILE.match(path.name)
        if not match:
            raise MigrationError(f"migration file name must look like 0001_create_users.sql, not {path.name}")
        text = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()
        found.append(Migration(match.group(1), match.group(2), text, checksum))
    for expected, migration in enumerate(found, start=1):
        if int(migration.version) != expected:
            raise MigrationError(f"migrations must be numbered 0001, 0002, ... without gaps (found {migration.version} "
                                 f"where {expected:04d} was expected)")
    return found


_CREATE_TABLE = """CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    checksum    TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL
)"""


def _applied(tx) -> dict[str, str]:
    return {row["version"]: row["checksum"] for row in tx.all("SELECT version, checksum FROM schema_migrations")}


def _verify(migrations: list[Migration], applied: dict[str, str]) -> None:
    known = {m.version: m for m in migrations}
    for version, checksum in applied.items():
        if version not in known:
            raise MigrationError(f"the database has migration {version}, which is not in the migrations folder")
        if known[version].checksum != checksum:
            raise MigrationError(f"migration {version} ({known[version].name}) was changed after it was applied: "
                                 "leave it as it was and add a new migration")


def migrate(database: Database, directory: Path | None = None, now: datetime | None = None) -> list[str]:
    """Apply every pending migration; returns the versions applied by this call."""
    migrations = load_migrations(directory)
    done: list[str] = []
    while True:
        with database.transaction(lock_key=MIGRATION_LOCK_KEY) as tx:
            tx.execute(_CREATE_TABLE)
            applied = _applied(tx)
            _verify(migrations, applied)
            pending = next((m for m in migrations if m.version not in applied), None)
            if pending is None:
                return done
            for statement in split_statements(pending.sql):
                tx.execute(statement)
            tx.execute("INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                       "VALUES (:version, :name, :checksum, :now)",
                       {"version": pending.version, "name": pending.name, "checksum": pending.checksum,
                        "now": now or datetime.now(UTC)})
            done.append(pending.version)


def pending_versions(database: Database, directory: Path | None = None) -> list[str]:
    """The versions that still have to be applied, WITHOUT creating anything (safe for a health check)."""
    migrations = load_migrations(directory)
    with database.transaction() as tx:
        try:
            applied = _applied(tx)
        except Exception as error:                                  # the table does not exist yet: nothing is applied
            if "schema_migrations" not in str(error):
                raise
            applied = {}
    _verify(migrations, applied)
    return [m.version for m in migrations if m.version not in applied]


def status(database: Database, directory: Path | None = None) -> list[MigrationStatus]:
    migrations = load_migrations(directory)
    with database.transaction() as tx:
        tx.execute(_CREATE_TABLE)
        applied = _applied(tx)
    return [MigrationStatus(m.version, m.name, m.version in applied) for m in migrations]


def main(argv: list[str]) -> int:
    from app.core.settings import Settings
    database = Database(Settings.from_env().database_url)
    if "--status" in argv:
        for item in status(database):
            print(f"{item.version} {item.name:<40} {'applied' if item.applied else 'PENDING'}")
        return 0
    applied = migrate(database)
    print(f"Applied: {', '.join(applied)}" if applied else "The database is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
