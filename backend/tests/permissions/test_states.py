"""Account and dataset states: suspended, expired, hidden, deleted, disabled owner, API keys."""
from datetime import UTC, datetime, timedelta

import pytest
from permission_cases import ACTOR_NAMES, ACTORS, IN_30_DAYS, NOW, OWNER_ID, dataset

from app.permissions import (
    AccountType, Action, Actor, Outcome, Role, Visibility, authorize, can_view, effective_visibility,
    resolve, visible_scope,
)

A = Action
PUBLIC, DOMAIN, PRIVATE = Visibility.PUBLIC, Visibility.DOMAIN, Visibility.PRIVATE


# ---------------------------------------------------------------- hidden by a moderator (F25)
@pytest.mark.parametrize("visibility", list(Visibility))
@pytest.mark.parametrize("who", ["anonymous", "student", "instructor", "temporary", "shared"])
def test_hidden_dataset_is_404_for_everybody_but_owner_and_admin(visibility, who):
    decision = authorize(ACTORS[who], dataset(visibility, hidden=True), A.VIEW, NOW)
    assert decision.outcome == Outcome.NOT_FOUND            # a share does not override a moderator


@pytest.mark.parametrize("action", [A.VIEW, A.DOWNLOAD, A.EDIT, A.DELETE, A.UPLOAD_VERSION])
def test_owner_keeps_control_of_a_hidden_dataset(action):
    assert authorize(ACTORS["owner"], dataset(PUBLIC, hidden=True), action, NOW).allowed


def test_only_an_admin_can_hide_or_unhide():
    hidden = dataset(PUBLIC, hidden=True)
    assert authorize(ACTORS["admin"], hidden, A.MODERATE, NOW).allowed
    assert authorize(ACTORS["owner"], hidden, A.MODERATE, NOW).outcome == Outcome.FORBIDDEN
    assert authorize(ACTORS["admin"], hidden, A.VIEW, NOW).allowed


# ---------------------------------------------------------------- soft-deleted
@pytest.mark.parametrize("who", ACTOR_NAMES)
@pytest.mark.parametrize("action", [A.VIEW, A.DOWNLOAD, A.EDIT, A.DELETE, A.REPORT, A.UPLOAD_VERSION])
def test_deleted_dataset_is_404_except_for_the_admin(who, action):
    decision = authorize(ACTORS[who], dataset(PUBLIC, deleted=True), action, NOW)
    if who == "admin" and action in (A.VIEW, A.DOWNLOAD, A.DELETE, A.REPORT):
        assert decision.allowed
    elif who == "admin":
        assert decision.outcome == Outcome.FORBIDDEN
    else:
        assert decision.outcome == Outcome.NOT_FOUND


@pytest.mark.parametrize("who, outcome", [
    ("owner", Outcome.ALLOW), ("admin", Outcome.ALLOW), ("student", Outcome.NOT_FOUND),
    ("anonymous", Outcome.NOT_FOUND), ("shared", Outcome.NOT_FOUND), ("temporary", Outcome.NOT_FOUND),
])
def test_restore(who, outcome):
    assert authorize(ACTORS[who], dataset(PRIVATE, deleted=True), A.RESTORE, NOW).outcome == outcome


# ---------------------------------------------------------------- owner disabled (FR-29.4)
@pytest.mark.parametrize("visibility", [PUBLIC, DOMAIN])
@pytest.mark.parametrize("who", ["anonymous", "student", "instructor", "temporary"])
def test_dataset_of_a_disabled_owner_acts_as_private(visibility, who):
    assert not can_view(ACTORS[who], dataset(visibility, owner_disabled=True), NOW)


def test_dataset_of_a_disabled_owner_stays_visible_to_shared_users_and_admins():
    ds = dataset(PUBLIC, owner_disabled=True)
    assert can_view(ACTORS["shared"], ds, NOW) and can_view(ACTORS["admin"], ds, NOW)


def test_effective_visibility():
    assert effective_visibility(dataset(PUBLIC)) == PUBLIC
    assert effective_visibility(dataset(PUBLIC, owner_disabled=True)) == PRIVATE
    assert effective_visibility(dataset(DOMAIN, owner_disabled=True)) == PRIVATE


# ---------------------------------------------------------------- suspended accounts
def test_a_suspended_user_acts_as_an_anonymous_visitor():
    suspended = Actor("student", suspended=True)
    assert can_view(suspended, dataset(PUBLIC), NOW)
    assert not can_view(suspended, dataset(DOMAIN), NOW)
    assert not can_view(suspended, dataset(PRIVATE, shared_with=frozenset({"student"})), NOW)
    assert not resolve(suspended, NOW).authenticated


def test_a_suspended_owner_cannot_manage_their_dataset():
    owner = Actor(OWNER_ID, suspended=True)
    assert authorize(owner, dataset(PUBLIC), A.EDIT, NOW).outcome == Outcome.UNAUTHENTICATED
    assert authorize(owner, dataset(PRIVATE), A.VIEW, NOW).outcome == Outcome.NOT_FOUND


def test_a_suspended_admin_has_no_power():
    admin = Actor("admin", role=Role.ADMIN, suspended=True)
    assert not can_view(admin, dataset(PRIVATE), NOW)
    assert authorize(admin, dataset(PUBLIC), A.MODERATE, NOW).outcome == Outcome.UNAUTHENTICATED


# ---------------------------------------------------------------- temporary accounts and expiry (FR-29)
def temp(**changes):
    values = dict(user_id="guest", account_type=AccountType.TEMPORARY, expires_at=NOW + timedelta(days=1))
    values.update(changes)
    return Actor(**values)


def test_an_active_temporary_account_sees_public_and_domain_datasets():
    guest = temp()
    assert can_view(guest, dataset(PUBLIC), NOW) and can_view(guest, dataset(DOMAIN), NOW)
    assert not can_view(guest, dataset(PRIVATE), NOW)


def test_expiry_boundary():
    guest = temp(expires_at=NOW)
    assert can_view(guest, dataset(DOMAIN), NOW - timedelta(seconds=1))      # still valid
    assert not can_view(guest, dataset(DOMAIN), NOW)                         # expired at the instant
    assert not can_view(guest, dataset(DOMAIN), NOW + timedelta(days=1))     # the day after (F29 acceptance)
    assert can_view(guest, dataset(PUBLIC), NOW + timedelta(days=1))         # then it is just a visitor


def test_expired_account_loses_shared_access_and_ownership():
    guest = temp(expires_at=NOW - timedelta(days=1))
    assert not can_view(guest, dataset(PRIVATE, shared_with=frozenset({"guest"})), NOW)
    assert authorize(guest, dataset(PUBLIC, owner_id="guest"), A.EDIT, NOW).outcome == Outcome.UNAUTHENTICATED


def test_temporary_account_upload_rights():
    no_upload = temp(user_id=OWNER_ID, upload_allowed=False)
    assert authorize(no_upload, dataset(PUBLIC), A.EDIT, NOW).allowed
    decision = authorize(no_upload, dataset(PUBLIC), A.UPLOAD_VERSION, NOW)
    assert decision.outcome == Outcome.FORBIDDEN
    assert authorize(temp(user_id=OWNER_ID), dataset(PUBLIC), A.UPLOAD_VERSION, NOW).allowed


def test_restricted_temporary_account_keeps_public_and_shared_only():
    guest = temp(restricted_to_shared=True)
    assert can_view(guest, dataset(PUBLIC), NOW)
    assert not can_view(guest, dataset(DOMAIN), NOW)
    assert can_view(guest, dataset(PRIVATE, shared_with=frozenset({"guest"})), NOW)


def test_temporary_accounts_cannot_be_admins_or_instructors():
    with pytest.raises(ValueError):
        Actor("x", role=Role.ADMIN, account_type=AccountType.TEMPORARY, expires_at=IN_30_DAYS)
    with pytest.raises(ValueError):
        Actor("x", role=Role.INSTRUCTOR, account_type=AccountType.TEMPORARY, expires_at=IN_30_DAYS)


def test_temporary_accounts_need_an_expiry_date():
    with pytest.raises(ValueError):
        Actor("x", account_type=AccountType.TEMPORARY)


def test_naive_datetimes_are_rejected():
    with pytest.raises(ValueError):
        Actor("x", account_type=AccountType.TEMPORARY, expires_at=datetime(2027, 1, 1))
    with pytest.raises(ValueError):
        can_view(ACTORS["student"], dataset(PUBLIC), datetime(2027, 3, 1))


def test_the_clock_defaults_to_now_in_utc():
    assert can_view(ACTORS["student"], dataset(PUBLIC))                      # no `now` given
    long_ago = datetime(2020, 1, 1, tzinfo=UTC)
    assert not can_view(temp(expires_at=long_ago), dataset(DOMAIN))          # expired in real time


# ---------------------------------------------------------------- admin through an API key
def test_admin_power_needs_an_interactive_session():
    key_admin = Actor("admin", role=Role.ADMIN, via_api_key=True)
    assert not resolve(key_admin, NOW).is_admin
    assert not can_view(key_admin, dataset(PRIVATE), NOW)                    # sees no one else's Private data
    assert authorize(key_admin, dataset(PUBLIC), A.MODERATE, NOW).outcome == Outcome.FORBIDDEN
    assert authorize(key_admin, dataset(PUBLIC), A.DELETE, NOW).outcome == Outcome.FORBIDDEN


def test_an_api_key_still_acts_as_its_owner_on_their_own_datasets():
    key_owner = Actor(OWNER_ID, via_api_key=True)
    assert authorize(key_owner, dataset(PRIVATE), A.EDIT, NOW).allowed
    assert authorize(key_owner, dataset(PRIVATE), A.UPLOAD_VERSION, NOW).allowed


def test_a_regular_admin_session_has_full_view_access():
    admin = ACTORS["admin"]
    for visibility in Visibility:
        assert can_view(admin, dataset(visibility, shared_with=frozenset()), NOW)


# ---------------------------------------------------------------- principals
def test_resolve_anonymous_and_roles():
    assert not resolve(Actor.anonymous(), NOW).authenticated
    assert resolve(ACTORS["admin"], NOW).is_admin
    assert not resolve(ACTORS["instructor"], NOW).is_admin
    assert resolve(ACTORS["instructor"], NOW).domain_access
    assert resolve(ACTORS["temporary"], NOW).temporary
    assert not resolve(ACTORS["temporary_restricted"], NOW).domain_access


def test_listing_scope_of_inactive_accounts_is_the_anonymous_one():
    expired = temp(expires_at=NOW - timedelta(seconds=1))
    assert visible_scope(expired, NOW) == visible_scope(Actor.anonymous(), NOW)
    assert visible_scope(Actor("s", suspended=True), NOW) == visible_scope(Actor.anonymous(), NOW)
