"""Database access: connections and transactions, SQL migrations and the repositories (users, datasets).

SQL-first by design (ADR 0006): the schema is plain SQL in `migrations/`, and the queries are plain SQL written in the
subset that PostgreSQL (production) and SQLite (the fast test database) both understand. The same contract tests run
against both; the PostgreSQL ones run in CI.
"""
from .connection import Database, DatabaseError, DatabaseUrl, IntegrityError, Tx, parse_database_url, to_pyformat

__all__ = ["Database", "DatabaseError", "DatabaseUrl", "IntegrityError", "Tx", "parse_database_url", "to_pyformat"]
