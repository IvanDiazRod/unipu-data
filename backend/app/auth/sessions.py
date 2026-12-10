"""Server-side sessions (FR-1.5, FR-1.6).

* The cookie holds a random token; the database holds only its SHA-256, so a leaked table cannot be used to sign in.
* A session expires after `idle_days` (14, FR-1.5) WITHOUT use: every use slides the window. The timestamp is written at
  most every few minutes, so reading a page is not a database write.
* Every request re-reads the user: a suspended user, or a temporary account past its expiry, loses the session at once
  and the row is deleted (FR-29.4), and a role change shows up immediately.
* Signing out deletes the row (FR-1.6); suspending an account or revoking a guest deletes all of its sessions.
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.db.connection import Tx, to_datetime
from app.db.users import UserRecord, Users
from app.permissions import AccountType

REFRESH_AFTER = timedelta(minutes=5)
MAX_TOKEN_LENGTH = 200


def new_token() -> str:
    return secrets.token_urlsafe(32)                      # 256 bits


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SessionInfo:
    user: UserRecord
    created_at: datetime
    last_seen_at: datetime
    refreshed: bool          # the sliding window was just extended: the cookie's own lifetime should be renewed too


class Sessions:
    def __init__(self, users: Users | None = None, idle_days: int = 14) -> None:
        if idle_days < 1:
            raise ValueError("idle_days must be at least 1")
        self.users = users or Users()
        self.idle = timedelta(days=idle_days)

    def create(self, tx: Tx, user_id: str, now: datetime) -> str:
        """Start a session; returns the token to put in the cookie (it is not stored anywhere else)."""
        token = new_token()
        tx.execute("INSERT INTO sessions (id, user_id, created_at, last_seen_at) VALUES (:id, :user, :now, :now)",
                   {"id": hash_token(token), "user": str(user_id), "now": now})
        return token

    def authenticate(self, tx: Tx, token: str | None, now: datetime) -> SessionInfo | None:
        """The session behind a cookie token, or None if there is none, it has been idle too long, or the user may no
        longer sign in. Expired and orphaned sessions are deleted."""
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return None
        session_id = hash_token(token)
        row = tx.one("SELECT id, user_id, created_at, last_seen_at FROM sessions WHERE id = :id", {"id": session_id})
        if row is None:
            return None
        last_seen, created = to_datetime(row["last_seen_at"]), to_datetime(row["created_at"])
        idle = max(timedelta(0), now - last_seen)                 # a clock that went backwards counts as zero
        user = self.users.get(tx, row["user_id"])
        if idle >= self.idle or user is None or not self._may_sign_in(user, now):
            tx.execute("DELETE FROM sessions WHERE id = :id", {"id": session_id})
            return None
        refreshed = idle >= REFRESH_AFTER
        if refreshed:
            tx.execute("UPDATE sessions SET last_seen_at = :now WHERE id = :id", {"now": now, "id": session_id})
            last_seen = now
        return SessionInfo(user, created, last_seen, refreshed)

    @staticmethod
    def _may_sign_in(user: UserRecord, now: datetime) -> bool:
        if user.suspended:
            return False
        return not (user.account_type == AccountType.TEMPORARY and user.expires_at is not None and user.expires_at <= now)

    def revoke(self, tx: Tx, token: str | None) -> bool:
        """Sign out (FR-1.6). True if there was such a session."""
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return False
        return tx.execute("DELETE FROM sessions WHERE id = :id", {"id": hash_token(token)}) == 1

    def revoke_all(self, tx: Tx, user_id: str) -> int:
        """Delete every session of a user (suspension, revoked or expired guest, FR-29.4). Returns how many."""
        return tx.execute("DELETE FROM sessions WHERE user_id = :user", {"user": str(user_id)})

    def purge_idle(self, tx: Tx, now: datetime) -> int:
        """Delete the sessions that have been idle too long (for a periodic cleanup job)."""
        return tx.execute("DELETE FROM sessions WHERE last_seen_at <= :limit", {"limit": now - self.idle})

    def count(self, tx: Tx, user_id: str) -> int:
        return int(tx.scalar("SELECT count(*) FROM sessions WHERE user_id = :user", {"user": str(user_id)}))
