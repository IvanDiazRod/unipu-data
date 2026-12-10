# 0006. SQL-first migrations and a portable data layer

Status: Accepted
Date: 2026-11-19

## Context
The SRS asks for PostgreSQL. The plan suggested SQLAlchemy with Alembic. The two rules that matter most in this layer are
also the hardest to get right: the last administrator must never be removed when two admins act at the same moment, and a
dataset list must show exactly what the permission rules allow. Both need to be tested against a real database, many times,
with real concurrent connections. The development environment cannot install SQLAlchemy, Alembic or a PostgreSQL server, so
writing the layer around them would have meant shipping its most critical part unrun.

## Decision
- The schema is plain SQL in `backend/app/db/migrations/` (`0001_name.sql`, ...), applied in order by a small runner that
  records a checksum of each file, refuses a file that was edited after it was applied, and applies each migration under a lock.
- The queries are plain SQL in the subset that PostgreSQL and SQLite share, behind one small module
  (`app/db/connection.py`) that hides the few differences: parameter style, datetimes, locking, integrity errors.
- Every database test runs against SQLite (fast, always) and against PostgreSQL (in CI, with a service container), so the
  same contract is checked on the engine used in development and on the one used in production.
- Everything that counts or changes administrators runs in a transaction that first takes one lock (a PostgreSQL advisory
  lock, or SQLite's `BEGIN IMMEDIATE`). An advisory lock is used rather than `SELECT ... FOR UPDATE` on the admins' rows,
  because two admins who change each other would lock the same rows in different orders and could deadlock.
- A dataset's `owner_disabled` flag is derived when it is read (owner suspended, or a temporary account past its expiry), never
  stored, so a dataset becomes private the instant its owner is disabled.

## Alternatives considered
SQLAlchemy and Alembic: the usual choice and likely right once there are many relations and queries; the SQL migrations can be
run from Alembic with `op.execute`, so moving later does not lose anything. A database trigger that refuses to remove the last
admin: a good second line of defence, but PostgreSQL-specific and not testable here. Row locks on the admins: see above.

## Consequences
The portable subset rules out some PostgreSQL features for now (JSONB, case-insensitive text type, enums, arrays, server-side
UUIDs); ids and timestamps are written by the application, and JSON is stored as text. When a feature needs them, such as
search over dataset metadata, a PostgreSQL-only migration can be added together with tests that run only on PostgreSQL. SQL
is written by hand, and one connection is opened per transaction until a pool is added. What only PostgreSQL can confirm
(the advisory lock, savepoints after an error, the exact dialect) is checked in CI, not in the development environment.
