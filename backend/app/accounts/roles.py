"""Roles, quotas by role and the "last admin" rule (F03; SRS 2.1, 4.3, FR-3.1 to FR-3.3, FR-26.1).

Everything here is plain logic over small snapshots. The part that needs the database (reading the
number of admins and changing a role in ONE transaction) is `RoleService`, which talks to a
`UserStore`; `InMemoryUserStore` (in `memory.py`) is the test double.

Rules
-----
* Only an administrator in an interactive session may change a role or suspend an account.
* Roles are Student (default), Instructor and Admin. Temporary accounts stay Students (SRS 2.1).
* Admin can only be given to an active domain account.
* The last ACTIVE admin cannot lose the Admin role (FR-3.3) and cannot be suspended. A suspended admin
  cannot act, so it does not count as an admin. The rule applies to everyone, not only to self-demotion.
* The quota follows the role: if the current quota is the default of the old role it becomes the
  default of the new role; a quota an admin set by hand is kept (FR-26.1).
* ADMIN_EMAILS only decides the role when an account is first created (FR-1.4, FR-3.2); later changes
  made by admins are never undone by the configuration.
* Every change produces an audit entry (FR-25.5).

Concurrency
-----------
"How many admins are there" is only true inside a transaction that also changes the role. If two
admins demote each other at the same time and each counts "2", nobody is left. `RoleService` does the
count and the write inside `store.transaction()`, which must lock the administrators' rows
(`SELECT ... FROM users WHERE role = 'admin' FOR UPDATE`, or an advisory lock), and it re-reads the
acting admin inside the transaction so a session that was demoted a moment ago has no power left.
"""
from __future__ import annotations

import re
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Protocol

from app.permissions import AccountType, Actor, Forbidden, NotFound, Role, Unauthenticated, resolve
from app.permissions.models import UserId

MB = 1024 * 1024
GB = 1024 * MB


# ======================================================================================
# Errors
# ======================================================================================


class AccountError(Exception):
    """Base of the account-management errors; `error_payload()` is the body required by SRS section 11."""

    status_code = 422
    code = "account_error"
    message = "The account could not be changed."

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)

    def error_payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


class InvalidRole(AccountError):
    status_code, code = 422, "invalid_role"
    message = "The role must be one of: student, instructor, admin."


class TemporaryAccountRole(AccountError):
    status_code, code = 422, "temporary_account_role"
    message = "A temporary account can only have the Student role."


class AccountSuspended(AccountError):
    status_code, code = 409, "account_suspended"
    message = "A suspended account cannot become an administrator. Reactivate it first."


class LastAdmin(AccountError):
    status_code, code = 409, "last_admin"
    message = "This is the last administrator. Make another user an administrator first."


# ======================================================================================
# Settings and snapshots
# ======================================================================================


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def parse_admin_emails(text: str) -> frozenset[str]:
    """'a@unipu.hr, B@unipu.hr; c@unipu.hr' -> {'a@unipu.hr', 'b@unipu.hr', 'c@unipu.hr'}."""
    return frozenset(normalize_email(part) for part in re.split(r"[,;\s]+", text or "") if part.strip())


@dataclass(frozen=True)
class RoleSettings:
    admin_emails: frozenset[str] = frozenset()          # ADMIN_EMAILS
    student_quota_bytes: int = 500 * MB                 # FR-26.1
    instructor_quota_bytes: int = 2 * GB                # "larger quota" (SRS 2.1); value to be confirmed
    admin_quota_bytes: int = 2 * GB                     # not specified in the SRS: same as an instructor

    def default_quota(self, role: Role, account_type: AccountType = AccountType.DOMAIN) -> int:
        """Temporary accounts start with 0 MB (view only) unless the admin grants a quota (FR-26.1)."""
        if account_type == AccountType.TEMPORARY:
            return 0
        return {Role.STUDENT: self.student_quota_bytes, Role.INSTRUCTOR: self.instructor_quota_bytes,
                Role.ADMIN: self.admin_quota_bytes}[role]


def initial_role(email: str, account_type: AccountType, settings: RoleSettings) -> Role:
    """The role of a new account: Admin if its email is in ADMIN_EMAILS (domain accounts only), else Student."""
    if account_type == AccountType.DOMAIN and normalize_email(email) in settings.admin_emails:
        return Role.ADMIN
    return Role.STUDENT


@dataclass(frozen=True)
class Account:
    """The fields of a user that the role rules look at."""

    user_id: UserId
    role: Role = Role.STUDENT
    account_type: AccountType = AccountType.DOMAIN
    suspended: bool = False
    quota_bytes: int = 500 * MB
    used_bytes: int = 0


@dataclass(frozen=True)
class AuditEntry:
    """What the audit log stores (SRS 10, FR-25.5): who, what, when (added by the database), target."""

    actor_id: UserId
    action: str
    target_type: str
    target_id: UserId
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RoleChangePlan:
    changed: bool
    old_role: Role
    new_role: Role
    old_quota_bytes: int
    new_quota_bytes: int
    over_quota: bool                  # the user already stores more than the new quota (kept, not deleted)
    audit: AuditEntry | None          # None when nothing changes


@dataclass(frozen=True)
class SuspensionPlan:
    changed: bool
    suspended: bool
    audit: AuditEntry | None


# ======================================================================================
# Pure rules
# ======================================================================================


def quota_after_role_change(account: Account, new_role: Role, settings: RoleSettings) -> int:
    """Default quota of the new role, unless the account has a quota set by hand (FR-26.1)."""
    old_default = settings.default_quota(account.role, account.account_type)
    if account.quota_bytes == old_default:
        return settings.default_quota(new_role, account.account_type)
    return account.quota_bytes


def _require_admin(actor: Actor, now: datetime | None) -> UserId:
    principal = resolve(actor, now)
    if not principal.authenticated:
        raise Unauthenticated()
    if not principal.is_admin:
        raise Forbidden()
    return principal.user_id


def plan_role_change(
    actor: Actor,
    target: Account,
    new_role: Role | str,
    active_admin_count: int,
    settings: RoleSettings = RoleSettings(),
    now: datetime | None = None,
) -> RoleChangePlan:
    """Decide a role change, or raise the reason it is not allowed.

    `active_admin_count` is the number of administrators that are not suspended, counted INSIDE the
    transaction that will save the change (see the module docstring).
    """
    actor_id = _require_admin(actor, now)
    try:
        new_role = Role(new_role.strip().lower() if isinstance(new_role, str) else new_role)
    except ValueError:
        raise InvalidRole() from None

    unchanged = RoleChangePlan(False, target.role, target.role, target.quota_bytes, target.quota_bytes,
                               target.used_bytes > target.quota_bytes, None)
    if new_role == target.role:
        return unchanged

    if target.account_type == AccountType.TEMPORARY and new_role != Role.STUDENT:
        raise TemporaryAccountRole()
    if new_role == Role.ADMIN and target.suspended:
        raise AccountSuspended()
    if target.role == Role.ADMIN and not target.suspended and active_admin_count <= 1:
        raise LastAdmin("You are the last administrator. Make another user an administrator first."
                        if actor_id == target.user_id else LastAdmin.message)

    new_quota = quota_after_role_change(target, new_role, settings)
    return RoleChangePlan(
        changed=True, old_role=target.role, new_role=new_role,
        old_quota_bytes=target.quota_bytes, new_quota_bytes=new_quota,
        over_quota=target.used_bytes > new_quota,
        audit=AuditEntry(actor_id, "role_change", "user", target.user_id, {
            "from": target.role.value, "to": new_role.value,
            "quota_from": target.quota_bytes, "quota_to": new_quota}),
    )


def plan_suspension(
    actor: Actor,
    target: Account,
    suspended: bool,
    active_admin_count: int,
    now: datetime | None = None,
) -> SuspensionPlan:
    """Suspend or reactivate an account. The last active administrator cannot be suspended."""
    actor_id = _require_admin(actor, now)
    if suspended == target.suspended:
        return SuspensionPlan(False, target.suspended, None)
    if suspended and target.role == Role.ADMIN and active_admin_count <= 1:
        raise LastAdmin("You are the last administrator and cannot suspend yourself."
                        if actor_id == target.user_id else "The last administrator cannot be suspended.")
    return SuspensionPlan(True, suspended, AuditEntry(
        actor_id, "suspend" if suspended else "reactivate", "user", target.user_id, {"role": target.role.value}))


# ======================================================================================
# The transactional part
# ======================================================================================


class UserStore(Protocol):
    """What `RoleService` needs from the database layer."""

    def transaction(self) -> AbstractContextManager[None]:
        """Begin a transaction that locks the administrators' rows; commit on success, roll back on error."""

    def get(self, user_id: UserId) -> Account | None: ...

    def count_active_admins(self) -> int: ...

    def save(self, account: Account) -> None: ...

    def add_audit(self, entry: AuditEntry) -> None: ...


class RoleService:
    def __init__(self, store: UserStore, settings: RoleSettings = RoleSettings()) -> None:
        self.store = store
        self.settings = settings

    def _fresh_actor(self, actor: Actor) -> Actor:
        """Re-read the acting admin inside the transaction: a stale session has no power left."""
        stored = self.store.get(actor.user_id) if actor.user_id is not None else None
        if stored is None:
            return Actor.anonymous()
        return replace(actor, role=stored.role, suspended=stored.suspended)

    def change_role(self, actor: Actor, target_id: UserId, new_role: Role | str,
                    now: datetime | None = None) -> RoleChangePlan:
        with self.store.transaction():
            fresh = self._fresh_actor(actor)
            target = self.store.get(target_id)
            if target is None:
                _require_admin(fresh, now)                       # non-admins learn nothing about user ids
                raise NotFound()
            plan = plan_role_change(fresh, target, new_role, self.store.count_active_admins(),
                                    self.settings, now)
            if plan.changed:
                self.store.save(replace(target, role=plan.new_role, quota_bytes=plan.new_quota_bytes))
                self.store.add_audit(plan.audit)
            return plan

    def set_suspended(self, actor: Actor, target_id: UserId, suspended: bool,
                      now: datetime | None = None) -> SuspensionPlan:
        with self.store.transaction():
            fresh = self._fresh_actor(actor)
            target = self.store.get(target_id)
            if target is None:
                _require_admin(fresh, now)
                raise NotFound()
            plan = plan_suspension(fresh, target, suspended, self.store.count_active_admins(), now)
            if plan.changed:
                self.store.save(replace(target, suspended=plan.suspended))
                self.store.add_audit(plan.audit)
            return plan
