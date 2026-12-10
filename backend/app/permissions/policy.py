"""The single place where access to a dataset is decided (F02, SRS 4.2).

Every endpoint that touches a dataset, a version, a table, a profile or a file asks
`authorize(actor, dataset, action)`; every listing (search, profile pages, API lists) uses
`visible_scope(actor)`. Nothing else may decide who sees what.

Rules implemented
-----------------
Visibility matrix (SRS 4.2), for VIEW and DOWNLOAD:

    ==========  =========  ================  ============  =====  =====
    visibility  anonymous  any domain user   shared user   owner  admin
    ==========  =========  ================  ============  =====  =====
    Public      yes        yes               yes           yes    yes
    Domain      no         yes               yes           yes    yes
    Private     no         no                yes           yes    yes
    ==========  =========  ================  ============  =====  =====

* A dataset the actor cannot view is a 404 for every action, anonymous visitors included (FR-2.3).
* Only a dataset the actor *can* view can answer 401 (not signed in) or 403 (signed in, not allowed),
  so a notebook-link edit is 404 on a dataset you cannot see and 403 on one you can (FR-23.5).
* Instructors get no automatic access (2.1): they are ordinary domain users, a student must share.
* Temporary accounts see Public and Domain datasets and datasets shared with them (FR-29.3); an
  account restricted to shared datasets loses the Domain level and keeps Public, which anybody can
  see without signing in. Expired or suspended accounts act as an anonymous visitor.
* Admin power needs an interactive session: through an API key an admin is an ordinary user.
* Moderation (F25): a hidden dataset is visible only to its owner and to admins. A soft-deleted dataset
  is visible only to admins; its owner can only restore it.
* A dataset whose owner is disabled behaves as Private whatever its stored visibility (FR-29.4),
  as a safety net until the expiry job rewrites it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from .models import (
    ANONYMOUS, AccountType, Action, Actor, DatasetAccess, Decision, Forbidden, NotFound,
    Outcome, Principal, Reason, Role, Unauthenticated, UserId, Visibility, require_aware,
)

# ======================================================================================
# Who may do what, besides viewing (change HERE if the supervisor decides otherwise)
# ======================================================================================


@dataclass(frozen=True)
class Rule:
    viewer: bool = False             # anyone who can view the dataset
    signed_in_viewer: bool = False   # anyone who can view it AND is signed in
    owner: bool = False
    admin: bool = False


# Taken from the REST API table (SRS 11) and FR-8.2, FR-23, FR-25.3, FR-29.4. "Admin: Full" in the
# visibility matrix is read as full *view* access; what an admin may change follows the API table.
RULES: dict[Action, Rule] = {
    Action.VIEW: Rule(viewer=True),
    Action.DOWNLOAD: Rule(viewer=True),
    Action.REPORT: Rule(signed_in_viewer=True),
    Action.EDIT: Rule(owner=True),
    Action.MANAGE_SHARES: Rule(owner=True),
    Action.MANAGE_NOTEBOOKS: Rule(owner=True),                  # "only the uploader" (FR-23)
    Action.UPLOAD_VERSION: Rule(owner=True),
    Action.DELETE: Rule(owner=True, admin=True),
    Action.DELETE_VERSION: Rule(owner=True, admin=True),        # FR-8.2
    Action.RERUN_PROFILING: Rule(owner=True, admin=True),       # FR-P.2
    Action.RESTORE: Rule(owner=True, admin=True),
    Action.MODERATE: Rule(admin=True),
    Action.TRANSFER: Rule(admin=True),
}


# ======================================================================================
# From the request's actor to what it may do now
# ======================================================================================


def _now(now: datetime | None) -> datetime:
    return datetime.now(UTC) if now is None else require_aware(now, "now")


def resolve(actor: Actor, now: datetime | None = None) -> Principal:
    """Apply suspension, expiry and API-key limits to an actor."""
    now = _now(now)
    if actor.user_id is None or actor.suspended:
        return ANONYMOUS
    temporary = actor.account_type == AccountType.TEMPORARY
    if temporary and now >= actor.expires_at:          # expires_at is validated for temporary accounts
        return ANONYMOUS
    return Principal(
        user_id=actor.user_id,
        is_admin=actor.role == Role.ADMIN and not temporary and not actor.via_api_key,
        domain_access=(not temporary) or (not actor.restricted_to_shared),
        upload_allowed=actor.upload_allowed,
        temporary=temporary,
    )


def effective_visibility(dataset: DatasetAccess) -> Visibility:
    """A dataset of a disabled owner is Private, whatever is stored."""
    return Visibility.PRIVATE if dataset.owner_disabled else dataset.visibility


# ======================================================================================
# Viewing: the visibility matrix
# ======================================================================================


def _is_owner(principal: Principal, dataset: DatasetAccess) -> bool:
    return principal.authenticated and principal.user_id == dataset.owner_id


def _view_reason(principal: Principal, dataset: DatasetAccess) -> Reason | None:
    """Why the principal may view the dataset, or None if it may not."""
    if dataset.deleted:
        return Reason.ADMIN if principal.is_admin else None
    if _is_owner(principal, dataset):
        return Reason.OWNER
    if principal.is_admin:
        return Reason.ADMIN
    if dataset.hidden:
        return None
    if principal.authenticated and principal.user_id in dataset.shared_with:
        return Reason.SHARED

    visibility = effective_visibility(dataset)
    if visibility == Visibility.PUBLIC:
        return Reason.PUBLIC
    if visibility == Visibility.DOMAIN and principal.domain_access:
        return Reason.TEMPORARY_MEMBER if principal.temporary else Reason.DOMAIN_MEMBER
    return None


def _why_hidden(dataset: DatasetAccess) -> Reason:
    if dataset.deleted:
        return Reason.DELETED
    return Reason.HIDDEN if dataset.hidden else Reason.NOT_VISIBLE


# ======================================================================================
# The single entry point
# ======================================================================================


def authorize(
    actor: Actor,
    dataset: DatasetAccess,
    action: Action | str = Action.VIEW,
    now: datetime | None = None,
) -> Decision:
    """Decide whether `actor` may perform `action` on `dataset`."""
    action = Action(action)
    principal = resolve(actor, now)
    owner = _is_owner(principal, dataset)

    def decision(outcome: Outcome, reason: Reason) -> Decision:
        return Decision(outcome, reason, action)

    # Restoring is the one thing allowed on a deleted dataset besides admin viewing.
    if action == Action.RESTORE:
        if not dataset.deleted:
            return decision(Outcome.NOT_FOUND, Reason.NOT_DELETED)
        if owner:
            return decision(Outcome.ALLOW, Reason.OWNER)
        if principal.is_admin:
            return decision(Outcome.ALLOW, Reason.ADMIN)
        return decision(Outcome.NOT_FOUND, Reason.DELETED)

    # Existence gate: whoever cannot view the dataset does not even learn that it exists.
    why = _view_reason(principal, dataset)
    if why is None:
        return decision(Outcome.NOT_FOUND, _why_hidden(dataset))

    rule = RULES[action]
    if rule.viewer:
        return decision(Outcome.ALLOW, why)
    if rule.signed_in_viewer and principal.authenticated:
        return decision(Outcome.ALLOW, Reason.SIGNED_IN)
    if rule.owner and owner:
        if action == Action.UPLOAD_VERSION and not principal.upload_allowed:
            return decision(Outcome.FORBIDDEN, Reason.UPLOAD_NOT_ALLOWED)
        return decision(Outcome.ALLOW, Reason.OWNER)
    if rule.admin and principal.is_admin:
        return decision(Outcome.ALLOW, Reason.ADMIN)

    if not principal.authenticated:
        return decision(Outcome.UNAUTHENTICATED, Reason.SIGN_IN_REQUIRED)
    return decision(Outcome.FORBIDDEN, Reason.NOT_ADMIN if rule.admin and not rule.owner else Reason.NOT_OWNER)


def can_view(actor: Actor, dataset: DatasetAccess, now: datetime | None = None) -> bool:
    return authorize(actor, dataset, Action.VIEW, now).allowed


def can_download(actor: Actor, dataset: DatasetAccess, now: datetime | None = None) -> bool:
    return authorize(actor, dataset, Action.DOWNLOAD, now).allowed


def dataset_not_found() -> NotFound:
    """The error for a dataset that does not exist: identical to the one for a dataset you cannot see."""
    return NotFound()


def require(actor: Actor, dataset: DatasetAccess, action: Action | str, now: datetime | None = None) -> Decision:
    """Like `authorize`, but raises NotFound / Forbidden / Unauthenticated when denied."""
    decision = authorize(actor, dataset, action, now)
    decision.raise_if_denied()
    return decision


# ======================================================================================
# Listings (FR-2.4): the same rules as a filter
# ======================================================================================


@dataclass(frozen=True)
class VisibilityScope:
    """Which datasets a listing may contain. Mirror of `authorize(..., VIEW)` for lists.

    As a SQL condition (the database layer must implement exactly this):

        deleted_at IS NULL AND (
              :everything
           OR owner_id = :user_id
           OR ( NOT hidden AND (
                    id IN (SELECT dataset_id FROM dataset_shares WHERE user_id = :user_id)
                 OR ( NOT owner_disabled AND visibility IN :visibilities ) ) ) )

    `visibilities` never contains Private. Soft-deleted datasets are never listed, not even for
    admins (they have their own trash view).
    """

    everything: bool                      # administrators
    visibilities: frozenset[Visibility]   # levels visible to this actor on their own
    user_id: UserId | None                # also visible: the user's own and shared datasets


def visible_scope(actor: Actor, now: datetime | None = None) -> VisibilityScope:
    principal = resolve(actor, now)
    levels = {Visibility.PUBLIC}
    if principal.domain_access and principal.authenticated:
        levels.add(Visibility.DOMAIN)
    return VisibilityScope(
        everything=principal.is_admin,
        visibilities=frozenset(levels),
        user_id=principal.user_id,
    )


def scope_allows(scope: VisibilityScope, dataset: DatasetAccess) -> bool:
    """Reference implementation of the scope, used to test the SQL version against."""
    if dataset.deleted:
        return False
    if scope.everything:
        return True
    user = scope.user_id
    if user is not None and dataset.owner_id == user:
        return True
    if dataset.hidden:
        return False
    if user is not None and user in dataset.shared_with:
        return True
    return effective_visibility(dataset) in scope.visibilities
