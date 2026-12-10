"""Data model of the permission layer (F02 visibility, F04 sharing, F29 temporary accounts).

These are small immutable snapshots. The database layer builds them (one `Actor` for the person
making the request, one `DatasetAccess` for the dataset) and passes them to `policy.authorize`.
Nothing here touches a database, a web framework or the clock.
"""
from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

UserId = Hashable


class Role(StrEnum):
    STUDENT = "student"
    INSTRUCTOR = "instructor"
    ADMIN = "admin"


class AccountType(StrEnum):
    DOMAIN = "domain"          # a unipu.hr account
    TEMPORARY = "temporary"    # an admin-created account for a person outside unipu.hr


class Visibility(StrEnum):
    PUBLIC = "public"
    DOMAIN = "domain"
    PRIVATE = "private"


class Action(StrEnum):
    VIEW = "view"                          # dataset page, versions, tables, profiles, notebook links
    DOWNLOAD = "download"                  # files (the signed URL is created after this check)
    REPORT = "report"                      # report a dataset to the moderators
    EDIT = "edit"                          # metadata, visibility, data dictionary
    MANAGE_SHARES = "manage_shares"
    MANAGE_NOTEBOOKS = "manage_notebooks"  # add, edit or remove example notebook links (FR-23)
    UPLOAD_VERSION = "upload_version"
    DELETE = "delete"                      # soft delete of the dataset
    DELETE_VERSION = "delete_version"
    RERUN_PROFILING = "rerun_profiling"
    RESTORE = "restore"                    # undo a soft delete (within 30 days)
    MODERATE = "moderate"                  # hide or unhide a reported dataset
    TRANSFER = "transfer"                  # change the owner (expired temporary accounts)


class Outcome(StrEnum):
    ALLOW = "allow"
    NOT_FOUND = "not_found"                # HTTP 404
    FORBIDDEN = "forbidden"                # HTTP 403
    UNAUTHENTICATED = "unauthenticated"    # HTTP 401


class Reason(StrEnum):
    """Why a decision was taken. For logs and tests only: never show it to the client."""

    # allowed
    OWNER = "owner"
    ADMIN = "admin"
    SHARED = "shared"
    PUBLIC = "public"
    DOMAIN_MEMBER = "domain_member"
    TEMPORARY_MEMBER = "temporary_member"
    SIGNED_IN = "signed_in"
    # denied
    NOT_VISIBLE = "not_visible"
    HIDDEN = "hidden"
    DELETED = "deleted"
    NOT_DELETED = "not_deleted"
    SIGN_IN_REQUIRED = "sign_in_required"
    NOT_OWNER = "not_owner"
    NOT_ADMIN = "not_admin"
    UPLOAD_NOT_ALLOWED = "upload_not_allowed"


def require_aware(value: datetime, what: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{what} must be a timezone-aware datetime")
    return value


@dataclass(frozen=True)
class Actor:
    """The person (or the anonymous visitor) making a request."""

    user_id: UserId | None
    role: Role = Role.STUDENT
    account_type: AccountType = AccountType.DOMAIN
    suspended: bool = False
    expires_at: datetime | None = None       # temporary accounts only: valid while now < expires_at
    upload_allowed: bool = True              # temporary accounts: the admin grants upload rights
    restricted_to_shared: bool = False       # temporary accounts: no access to Domain datasets (FR-29.3)
    via_api_key: bool = False                # authenticated with an API key instead of a session

    def __post_init__(self) -> None:
        if self.account_type == AccountType.TEMPORARY:
            if self.role != Role.STUDENT:
                raise ValueError("a temporary account can only have the Student role")
            if self.expires_at is None:
                raise ValueError("a temporary account needs an expiry date")
        if self.expires_at is not None:
            require_aware(self.expires_at, "expires_at")

    @classmethod
    def anonymous(cls) -> Actor:
        return cls(user_id=None)


@dataclass(frozen=True)
class Principal:
    """What an actor may do *right now*, after applying suspension, expiry and API-key limits."""

    user_id: UserId | None
    is_admin: bool
    domain_access: bool        # may see datasets whose visibility is Domain
    upload_allowed: bool
    temporary: bool = False    # a temporary account (shown as a badge; used in reasons)

    @property
    def authenticated(self) -> bool:
        return self.user_id is not None


ANONYMOUS = Principal(user_id=None, is_admin=False, domain_access=False, upload_allowed=False)


@dataclass(frozen=True)
class DatasetAccess:
    """Everything the permission rules need to know about a dataset."""

    owner_id: UserId
    visibility: Visibility
    shared_with: frozenset[UserId] = frozenset()
    deleted: bool = False             # soft-deleted (deleted_at is set)
    hidden: bool = False              # hidden by a moderator (F25)
    owner_disabled: bool = False      # owner is suspended or their temporary account expired (FR-29.4)
    dataset_id: object | None = None  # only for logging


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    reason: Reason
    action: Action

    @property
    def allowed(self) -> bool:
        return self.outcome == Outcome.ALLOW

    @property
    def http_status(self) -> int:
        return {Outcome.ALLOW: 200, Outcome.NOT_FOUND: 404, Outcome.FORBIDDEN: 403,
                Outcome.UNAUTHENTICATED: 401}[self.outcome]

    def raise_if_denied(self) -> None:
        if self.outcome == Outcome.NOT_FOUND:
            raise NotFound()
        if self.outcome == Outcome.FORBIDDEN:
            raise Forbidden()
        if self.outcome == Outcome.UNAUTHENTICATED:
            raise Unauthenticated()


class AccessDenied(Exception):
    """Base of the three denial errors. `error_payload()` is the body required by SRS section 11."""

    status_code: int
    code: str
    message: str

    def __init__(self) -> None:
        super().__init__(self.message)

    def error_payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


class NotFound(AccessDenied):
    status_code, code, message = 404, "not_found", "The requested resource was not found."


class Forbidden(AccessDenied):
    status_code, code, message = 403, "forbidden", "You do not have permission to do this."


class Unauthenticated(AccessDenied):
    status_code, code, message = 401, "unauthenticated", "Sign in is required."
