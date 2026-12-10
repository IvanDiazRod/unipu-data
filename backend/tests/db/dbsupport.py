"""Test helpers: one fresh database per test, on SQLite (always) or PostgreSQL (when TEST_DATABASE_URL is set, as in CI).

Every test that takes a `backend` runs once per backend, so the same contract is checked against the fast test database
and the production one. On PostgreSQL each test gets its own schema, dropped afterwards.
"""
import os
import tempfile
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from app.db import Database
from app.db.migrate import migrate

BACKENDS = ["sqlite", "postgresql"]
NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


def postgres_url():
    return os.environ.get("TEST_DATABASE_URL")


@contextmanager
def database(backend, migrated=True):
    """A Database on `backend`, with the real schema applied unless `migrated=False`."""
    if backend == "sqlite":
        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{directory}/test.db")
            if migrated:
                migrate(db, now=NOW)
            yield db
        return
    url = postgres_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set: PostgreSQL tests run in CI")
    schema = "t_" + uuid.uuid4().hex[:12]
    admin = Database(url)
    with admin.transaction() as tx:
        tx.execute(f"CREATE SCHEMA {schema}")
    db = Database(url, schema=schema)
    try:
        if migrated:
            migrate(db, now=NOW)
        yield db
    finally:
        with admin.transaction() as tx:
            tx.execute(f"DROP SCHEMA {schema} CASCADE")


def add_user(tx, user_id, email=None, handle=None, **columns):
    """Insert a user with sensible defaults; any column can be overridden."""
    values = {"id": user_id, "email": email or f"{user_id}@unipu.hr", "handle": handle or f"user-{user_id}",
              "quota_bytes": 500 * 1024 * 1024, "created_at": NOW}
    values.update(columns)
    names = ", ".join(values)
    marks = ", ".join(f":{k}" for k in values)
    tx.execute(f"INSERT INTO users ({names}) VALUES ({marks})", values)


def add_dataset(tx, dataset_id, owner_id, visibility="private", **columns):
    values = {"id": dataset_id, "owner_id": owner_id, "slug": f"slug-{dataset_id}", "title": f"Title {dataset_id}",
              "visibility": visibility, "created_at": NOW, "updated_at": NOW}
    values.update(columns)
    names = ", ".join(values)
    marks = ", ".join(f":{k}" for k in values)
    tx.execute(f"INSERT INTO datasets ({names}) VALUES ({marks})", values)
