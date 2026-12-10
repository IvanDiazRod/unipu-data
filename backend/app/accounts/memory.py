"""In-memory `UserStore`, used by the tests (and as a model for the SQL implementation)."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager

from app.permissions import Role

from .roles import Account, AuditEntry


class InMemoryUserStore:
    """A tiny database: one global lock stands in for "lock the administrators' rows".

    `safe=False` removes the lock (what happens if the SQL forgets `FOR UPDATE`); `delay` makes each
    read and write yield to other threads, so a missing lock is easy to provoke in a test.
    A failed transaction is rolled back.
    """

    def __init__(self, accounts: list[Account] | None = None, safe: bool = True, delay: float = 0.0) -> None:
        self.users = {a.user_id: a for a in (accounts or [])}
        self.audit: list[AuditEntry] = []
        self.safe, self.delay = safe, delay
        self._lock = threading.RLock()

    @contextmanager
    def transaction(self):
        if self.safe:
            self._lock.acquire()
        snapshot = (dict(self.users), list(self.audit))
        try:
            yield
        except BaseException:
            self.users, self.audit = snapshot[0], snapshot[1]
            raise
        finally:
            if self.safe:
                self._lock.release()

    def _pause(self) -> None:
        if self.delay:
            time.sleep(self.delay)

    def get(self, user_id):
        self._pause()
        return self.users.get(user_id)

    def count_active_admins(self) -> int:
        self._pause()
        return sum(1 for a in self.users.values() if a.role == Role.ADMIN and not a.suspended)

    def save(self, account: Account) -> None:
        self._pause()
        self.users[account.user_id] = account

    def add_audit(self, entry: AuditEntry) -> None:
        self.audit.append(entry)
