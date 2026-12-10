"""Users in the database: creating them, reading them as `Actor`/`Account`, quotas, and the `UserStore` that makes the
last-admin rule safe under concurrency (app.accounts.roles).
"""
from __future__ import annotations

import contextvars
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from app.accounts import Account, AccountError, AuditEntry, RoleSettings, initial_role
from app.accounts.handles import handle_candidates, handle_from_email, is_valid_handle
from app.permissions import AccountType, Actor, Role

from .audit import add_audit
from .connection import ADMIN_SET_LOCK_KEY, Database, IntegrityError, Tx, to_datetime


class AccountAlreadyExists(AccountError):
    status_code, code = 409, "account_exists"
    message = "An account with this email address already exists."


class HandleTaken(AccountError):
    status_code, code = 409, "handle_taken"
    message = "This handle is already in use."


class InvalidHandle(AccountError):
    status_code, code = 422, "invalid_handle"
    message = "A handle has 3 to 32 letters, digits or single hyphens, and is not a reserved word."


@dataclass(frozen=True)
class UserRecord:
    id: str
    email: str
    handle: str
    display_name: str
    google_sub: str | None
    role: Role
    account_type: AccountType
    suspended: bool
    quota_bytes: int
    used_bytes: int
    expires_at: datetime | None
    upload_allowed: bool
    restricted_to_shared: bool
    created_at: datetime
    last_seen_at: datetime | None

    def to_actor(self, via_api_key: bool = False) -> Actor:
        """The snapshot the permission rules work with."""
        return Actor(user_id=self.id, role=self.role, account_type=self.account_type, suspended=self.suspended,
                     expires_at=self.expires_at, upload_allowed=self.upload_allowed,
                     restricted_to_shared=self.restricted_to_shared, via_api_key=via_api_key)

    def to_account(self) -> Account:
        """The snapshot the role rules work with."""
        return Account(self.id, self.role, self.account_type, self.suspended, self.quota_bytes, self.used_bytes)


def _record(row: dict) -> UserRecord:
    return UserRecord(
        id=row["id"], email=row["email"], handle=row["handle"], display_name=row["display_name"],
        google_sub=row["google_sub"], role=Role(row["role"]), account_type=AccountType(row["account_type"]),
        suspended=bool(row["suspended"]), quota_bytes=int(row["quota_bytes"]), used_bytes=int(row["used_bytes"]),
        expires_at=to_datetime(row["expires_at"]), upload_allowed=bool(row["upload_allowed"]),
        restricted_to_shared=bool(row["restricted_to_shared"]), created_at=to_datetime(row["created_at"]),
        last_seen_at=to_datetime(row["last_seen_at"]))


def normalize_email(email: str) -> str:
    return email.strip().casefold()


class Users:
    """Queries about users. Every method takes the transaction it should run in."""

    MAX_HANDLE_ATTEMPTS = 200

    def __init__(self, role_settings: RoleSettings | None = None) -> None:
        self.role_settings = role_settings or RoleSettings()

    # ---------------------------------------------------------------- reading
    def get(self, tx: Tx, user_id: str) -> UserRecord | None:
        row = tx.one("SELECT * FROM users WHERE id = :id", {"id": str(user_id)})
        return None if row is None else _record(row)

    def by_email(self, tx: Tx, email: str) -> UserRecord | None:
        row = tx.one("SELECT * FROM users WHERE lower(email) = :email", {"email": normalize_email(email)})
        return None if row is None else _record(row)

    def by_handle(self, tx: Tx, handle: str) -> UserRecord | None:
        row = tx.one("SELECT * FROM users WHERE lower(handle) = :handle", {"handle": handle.strip().casefold()})
        return None if row is None else _record(row)

    def by_google_sub(self, tx: Tx, google_sub: str) -> UserRecord | None:
        row = tx.one("SELECT * FROM users WHERE google_sub = :sub", {"sub": google_sub})
        return None if row is None else _record(row)

    def active_admin_count(self, tx: Tx) -> int:
        return int(tx.scalar("SELECT count(*) FROM users WHERE role = 'admin' AND NOT suspended"))

    # ---------------------------------------------------------------- creating
    def create(
        self,
        tx: Tx,
        *,
        email: str,
        now: datetime,
        display_name: str = "",
        google_sub: str | None = None,
        account_type: AccountType = AccountType.DOMAIN,
        expires_at: datetime | None = None,
        handle: str | None = None,
        user_id: str | None = None,
        upload_allowed: bool = True,
        restricted_to_shared: bool = False,
    ) -> UserRecord:
        """Create an account. The role comes from ADMIN_EMAILS (domain accounts only) and the quota from the role.

        Without a `handle` one is made from the email address (`ana.horvat@...` gives `ana-horvat`, then `ana-horvat-2`
        if taken). Raises AccountAlreadyExists, HandleTaken or InvalidHandle.
        """
        email = normalize_email(email)
        if account_type == AccountType.TEMPORARY and expires_at is None:
            raise ValueError("a temporary account needs an expiry date")
        if self.by_email(tx, email) or (google_sub and self.by_google_sub(tx, google_sub)):
            raise AccountAlreadyExists()
        role = initial_role(email, account_type, self.role_settings)
        values = {
            "id": user_id or uuid.uuid4().hex, "email": email, "display_name": display_name, "google_sub": google_sub,
            "role": role, "account_type": account_type, "quota_bytes": self.role_settings.default_quota(role, account_type),
            "expires_at": expires_at, "upload_allowed": upload_allowed, "restricted_to_shared": restricted_to_shared,
            "created_at": now,
        }
        columns = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)

        def insert(candidate: str) -> None:
            tx.execute(f"INSERT INTO users ({columns}, handle) VALUES ({marks}, :handle)", {**values, "handle": candidate})

        if handle is not None:
            handle = handle.strip().lower()                    # `Ana` and `ana` are the same handle (the unique index ignores case)
            if not is_valid_handle(handle):
                raise InvalidHandle()
            if self.by_handle(tx, handle):
                raise HandleTaken()
            try:
                with tx.savepoint():
                    insert(handle)
            except IntegrityError:
                if self.by_handle(tx, handle):
                    raise HandleTaken() from None
                raise
        else:
            for attempt, candidate in enumerate(handle_candidates(handle_from_email(email))):
                if attempt >= self.MAX_HANDLE_ATTEMPTS:
                    raise HandleTaken()
                if self.by_handle(tx, candidate):
                    continue
                try:
                    with tx.savepoint():
                        insert(candidate)
                    break
                except IntegrityError:
                    if self.by_handle(tx, candidate):          # somebody took it between the check and the insert
                        continue
                    raise
        return self.get(tx, values["id"])

    # ---------------------------------------------------------------- small updates
    def touch(self, tx: Tx, user_id: str, now: datetime) -> None:
        tx.execute("UPDATE users SET last_seen_at = :now WHERE id = :id", {"now": now, "id": str(user_id)})

    def reserve_bytes(self, tx: Tx, user_id: str, size: int) -> bool:
        """Count `size` bytes against the quota, atomically: False (and nothing changes) if it would not fit."""
        if size < 0:
            raise ValueError("size must not be negative")
        return tx.execute("UPDATE users SET used_bytes = used_bytes + :size "
                          "WHERE id = :id AND used_bytes + :size <= quota_bytes",
                          {"size": size, "id": str(user_id)}) == 1

    def release_bytes(self, tx: Tx, user_id: str, size: int) -> None:
        """Give bytes back (a deleted file). The counter never goes below zero."""
        if size < 0:
            raise ValueError("size must not be negative")
        tx.execute("UPDATE users SET used_bytes = CASE WHEN used_bytes > :size THEN used_bytes - :size ELSE 0 END "
                   "WHERE id = :id", {"size": size, "id": str(user_id)})


# ======================================================================================
# The UserStore of app.accounts.roles
# ======================================================================================


class SqlUserStore:
    """`UserStore` over the database: what makes the last-admin rule safe when two admins act at the same moment.

    `transaction()` opens a database transaction that first takes the administrators lock (a PostgreSQL advisory lock, or
    SQLite's `BEGIN IMMEDIATE`). Counting the admins, re-reading the acting admin and writing the change then happen with
    nobody else counting or changing administrators, and a transaction that waited sees what the previous one committed.

    An advisory lock is used instead of `SELECT ... FOR UPDATE` on the admins' rows because row locks taken by two admins
    who change each other (each locks the set of admins in its own order) can deadlock; one lock cannot.
    `save` writes only role, suspension and quota: never `used_bytes`, which an upload may be changing at that moment.
    """

    def __init__(self, database: Database, clock=None) -> None:
        self.database = database
        self._clock = clock or (lambda: datetime.now(UTC))
        self._current: contextvars.ContextVar[Tx | None] = contextvars.ContextVar(f"tx_{id(self)}", default=None)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._current.get() is not None:
            raise RuntimeError("this store is already inside a transaction")
        with self.database.transaction(lock_key=ADMIN_SET_LOCK_KEY) as tx:
            token = self._current.set(tx)
            try:
                yield
            finally:
                self._current.reset(token)

    def _tx(self) -> Tx:
        tx = self._current.get()
        if tx is None:
            raise RuntimeError("the store must be used inside `with store.transaction():`")
        return tx

    def get(self, user_id) -> Account | None:
        row = self._tx().one("SELECT * FROM users WHERE id = :id", {"id": str(user_id)})
        return None if row is None else _record(row).to_account()

    def count_active_admins(self) -> int:
        return int(self._tx().scalar("SELECT count(*) FROM users WHERE role = 'admin' AND NOT suspended"))

    def save(self, account: Account) -> None:
        changed = self._tx().execute(
            "UPDATE users SET role = :role, suspended = :suspended, quota_bytes = :quota WHERE id = :id",
            {"role": account.role, "suspended": account.suspended, "quota": account.quota_bytes,
             "id": str(account.user_id)})
        if changed != 1:
            raise LookupError(f"user {account.user_id!r} does not exist")

    def add_audit(self, entry: AuditEntry) -> None:
        add_audit(self._tx(), entry, self._clock())
