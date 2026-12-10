"""The readiness checks: database, pending migrations, queue."""
import os
import tempfile

import pytest

from app.core.health import run_checks
from app.core.readiness import PendingMigrations, database_check, migrations_check, readiness_checks_for, valkey_check
from app.core.settings import Settings
from app.core.valkey import ValkeyError
from app.db import Database
from app.db.migrate import migrate, pending_versions
from valkeysupport import FakeValkey

ENV = {"SESSION_SECRET": "s3cret-" + "x" * 40, "DATABASE_URL": "postgresql+psycopg://u:dbpass-123@db.invalid/unipu",
       "VALKEY_URL": "redis://valkey.invalid:6379/0"}


def sqlite_url(directory):
    return f"sqlite:///{directory}/ready.db"


def test_the_database_check_passes_on_a_working_database_and_fails_on_a_broken_one():
    with tempfile.TemporaryDirectory() as directory:
        database_check(sqlite_url(directory))()
        with pytest.raises(Exception):
            database_check(f"sqlite:///{directory}/no/such/folder/x.db")()


def test_pending_migrations_make_the_service_not_ready_without_changing_the_database():
    with tempfile.TemporaryDirectory() as directory:
        url = sqlite_url(directory)
        check = migrations_check(url)
        with pytest.raises(PendingMigrations):
            check()
        with Database(url).transaction() as tx:
            tables = [r["name"] for r in tx.all("SELECT name FROM sqlite_master WHERE type = 'table'")]
        assert "schema_migrations" not in tables                      # a health probe must not create anything
        migrate(Database(url))
        check()                                                        # up to date now


def test_a_database_behind_the_code_is_reported_with_the_versions_missing():
    from app.db.migrate import load_migrations
    versions = [m.version for m in load_migrations()]
    with tempfile.TemporaryDirectory() as directory:
        db = Database(sqlite_url(directory))
        assert pending_versions(db) == versions
        migrate(db)
        assert pending_versions(db) == []
        with db.transaction() as tx:
            tx.execute("DELETE FROM schema_migrations WHERE version = :v", {"v": versions[-1]})
        assert pending_versions(db) == [versions[-1]]


def test_the_valkey_check():
    server = FakeValkey()
    try:
        valkey_check(server.url())()
    finally:
        server.stop()
    with pytest.raises(ValkeyError):
        valkey_check("redis://127.0.0.1:1")()


def test_the_checks_for_a_deployment_are_named_and_report_failures_without_secrets():
    checks = readiness_checks_for(Settings.from_env(ENV))
    assert list(checks) == ["database", "migrations", "valkey"]
    report = run_checks(checks, timeout=5.0)
    assert not report.ok and report.http_status == 503
    shown = str(report.to_dict())
    assert "dbpass-123" not in shown and "db.invalid" not in shown and "valkey.invalid" not in shown
    assert all(not c.ok and c.error and " " not in c.error for c in report.checks)          # only the kind of error


def test_all_three_pass_together():
    with tempfile.TemporaryDirectory() as directory:
        url = sqlite_url(directory)
        migrate(Database(url))
        server = FakeValkey()
        try:
            report = run_checks({"database": database_check(url), "migrations": migrations_check(url),
                                 "valkey": valkey_check(server.url())})
        finally:
            server.stop()
        assert report.ok and [c.name for c in report.checks] == ["database", "migrations", "valkey"]


def test_the_database_check_against_a_real_postgresql_in_ci():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set: this runs in CI")
    database_check(url)()
