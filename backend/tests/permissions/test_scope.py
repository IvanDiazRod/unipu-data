"""Listings must show exactly what `authorize(..., VIEW)` allows (FR-2.4).

The search, profile pages and API lists filter with `visible_scope`, and the database query is a
translation of it. These tests compare the two decision paths on EVERY combination of actor and
dataset state, so a rule changed in one place and forgotten in the other cannot go unnoticed.
"""
from datetime import timedelta
from itertools import product

import pytest
from permission_cases import ACTORS, IN_30_DAYS, NOW, OWNER_ID, SHARED_ID

from app.permissions import (
    AccountType, Action, Actor, DatasetAccess, Role, Visibility, authorize, scope_allows, visible_scope,
)

# Every kind of actor, including the inactive and the API-key ones.
EXTRA_ACTORS = {
    "suspended_student": Actor("suspended_student", suspended=True),
    "suspended_admin": Actor("suspended_admin", role=Role.ADMIN, suspended=True),
    "expired_temporary": Actor("expired_temporary", account_type=AccountType.TEMPORARY,
                               expires_at=NOW - timedelta(seconds=1)),
    "admin_via_key": Actor("admin_via_key", role=Role.ADMIN, via_api_key=True),
    "owner_via_key": Actor(OWNER_ID, via_api_key=True),
    "suspended_owner": Actor(OWNER_ID, suspended=True),
    "temporary_owner": Actor("temp_owner", account_type=AccountType.TEMPORARY, expires_at=IN_30_DAYS),
}
ALL_ACTORS = {**ACTORS, **EXTRA_ACTORS}


def all_datasets(actor: Actor):
    """Every combination of the dataset states, owned by the actor or by somebody else."""
    for visibility, hidden, disabled, deleted, shared, owned in product(
        Visibility, (False, True), (False, True), (False, True), (False, True), (False, True)
    ):
        owner = actor.user_id if owned and actor.user_id is not None else "somebody_else"
        shares = {"someone_unrelated"}
        if shared and actor.user_id is not None:
            shares.add(actor.user_id)
        yield DatasetAccess(owner_id=owner, visibility=visibility, shared_with=frozenset(shares),
                            hidden=hidden, owner_disabled=disabled, deleted=deleted)


@pytest.mark.parametrize("name", list(ALL_ACTORS))
def test_scope_equals_authorize_view_for_every_combination(name):
    actor = ALL_ACTORS[name]
    scope = visible_scope(actor, NOW)
    checked = 0
    for ds in all_datasets(actor):
        from_authorize = authorize(actor, ds, Action.VIEW, NOW).allowed and not ds.deleted
        assert scope_allows(scope, ds) == from_authorize, (name, ds)
        checked += 1
    assert checked == 3 * 2 ** 5


def test_listings_never_include_deleted_datasets_even_for_admins():
    scope = visible_scope(ACTORS["admin"], NOW)
    ds = DatasetAccess(owner_id="x", visibility=Visibility.PUBLIC, deleted=True)
    assert not scope_allows(scope, ds)
    assert authorize(ACTORS["admin"], ds, Action.VIEW, NOW).allowed          # direct access is still possible


@pytest.mark.parametrize(
    "name, levels, everything",
    [
        ("anonymous", {Visibility.PUBLIC}, False),
        ("student", {Visibility.PUBLIC, Visibility.DOMAIN}, False),
        ("instructor", {Visibility.PUBLIC, Visibility.DOMAIN}, False),
        ("temporary", {Visibility.PUBLIC, Visibility.DOMAIN}, False),
        ("temporary_restricted", {Visibility.PUBLIC}, False),
        ("admin", {Visibility.PUBLIC, Visibility.DOMAIN}, True),
        ("admin_via_key", {Visibility.PUBLIC, Visibility.DOMAIN}, False),
        ("expired_temporary", {Visibility.PUBLIC}, False),
    ],
)
def test_scope_contents(name, levels, everything):
    scope = visible_scope(ALL_ACTORS[name], NOW)
    assert scope.visibilities == frozenset(levels)
    assert scope.everything is everything
    assert Visibility.PRIVATE not in scope.visibilities                 # Private is never visible on its own


def test_scope_carries_the_user_id_only_for_active_signed_in_users():
    assert visible_scope(ACTORS["anonymous"], NOW).user_id is None
    assert visible_scope(EXTRA_ACTORS["suspended_student"], NOW).user_id is None
    assert visible_scope(EXTRA_ACTORS["expired_temporary"], NOW).user_id is None
    assert visible_scope(ACTORS["student"], NOW).user_id == "student"


def test_scope_is_immutable_and_hashable():
    scope = visible_scope(ACTORS["student"], NOW)
    assert hash(scope) == hash(visible_scope(ACTORS["student"], NOW))
    with pytest.raises(Exception):
        scope.everything = True


# ---------------------------------------------------------------- general properties
def test_a_share_never_reduces_access_and_a_revoked_share_never_adds_it():
    for name, actor in ALL_ACTORS.items():
        for ds in all_datasets(actor):
            if ds.deleted:
                continue
            without = DatasetAccess(**{**ds.__dict__, "shared_with": frozenset()})
            with_share = DatasetAccess(**{**ds.__dict__,
                                          "shared_with": frozenset({actor.user_id}) if actor.user_id else frozenset()})
            before = authorize(actor, without, Action.VIEW, NOW).allowed
            after = authorize(actor, with_share, Action.VIEW, NOW).allowed
            assert after or not before, (name, ds)                      # monotonic: access never lost by sharing


def test_hidden_and_deleted_never_widen_access():
    for name, actor in ALL_ACTORS.items():
        for ds in all_datasets(actor):
            base = DatasetAccess(**{**ds.__dict__, "hidden": False, "deleted": False})
            for changed in ({"hidden": True}, {"deleted": True}):
                tightened = DatasetAccess(**{**ds.__dict__, **changed})
                if authorize(actor, tightened, Action.VIEW, NOW).allowed:
                    assert authorize(actor, base, Action.VIEW, NOW).allowed, (name, changed)


def test_nobody_but_the_owner_or_an_admin_can_change_anything():
    """No actor other than the owner (and admins for their listed actions) is ever allowed to write."""
    writes = [Action.EDIT, Action.MANAGE_SHARES, Action.MANAGE_NOTEBOOKS, Action.UPLOAD_VERSION]
    for name, actor in ALL_ACTORS.items():
        for ds in all_datasets(actor):
            for action in writes:
                if authorize(actor, ds, action, NOW).allowed:
                    assert actor.user_id == ds.owner_id and not actor.suspended, (name, action, ds)


def test_an_actor_without_a_valid_session_never_gets_more_than_an_anonymous_visitor():
    anonymous = Actor.anonymous()
    for name in ("suspended_student", "suspended_admin", "expired_temporary"):
        actor = ALL_ACTORS[name]
        for ds in all_datasets(actor):
            for action in Action:
                mine = authorize(actor, ds, action, NOW)
                theirs = authorize(anonymous, ds, action, NOW)
                assert mine.outcome == theirs.outcome, (name, action, ds)
