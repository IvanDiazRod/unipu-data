"""The checks behind `/readyz`: can the API reach its database and its queue, and is the schema up to date?

Each check is a function that raises when something is wrong (see app.core.health). They open a short connection each
time they run, which is fine at the rate of a health probe.
"""
from __future__ import annotations

from collections.abc import Callable

from app.db import Database
from app.db.migrate import pending_versions

from .settings import Settings
from .valkey import ping_valkey


class PendingMigrations(Exception):
    """The code expects a newer database schema than the one in the database."""


def database_check(url: str) -> Callable[[], None]:
    def check() -> None:
        with Database(url, timeout=2.0).transaction() as tx:
            tx.scalar("SELECT 1")
    return check


def migrations_check(url: str) -> Callable[[], None]:
    def check() -> None:
        if pending_versions(Database(url, timeout=2.0)):
            raise PendingMigrations()
    return check


def valkey_check(url: str) -> Callable[[], None]:
    def check() -> None:
        ping_valkey(url, timeout=2.0)
    return check


def readiness_checks_for(settings: Settings) -> dict[str, Callable[[], None]]:
    return {
        "database": database_check(settings.database_url),
        "migrations": migrations_check(settings.database_url),
        "valkey": valkey_check(settings.valkey_url),
    }
