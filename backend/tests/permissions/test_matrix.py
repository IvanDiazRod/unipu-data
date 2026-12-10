"""The visibility matrix of SRS 4.2, cell by cell (acceptance criterion of F02), plus F04 sharing."""
import pytest
from permission_cases import ACTOR_NAMES, ACTORS, NOW, OWNER_ID, SHARED_ID, dataset

from app.permissions import (
    AccountType, Action, Actor, Outcome, Reason, Role, Visibility, authorize, can_download, can_view,
)

P, D, V = Visibility.PUBLIC, Visibility.DOMAIN, Visibility.PRIVATE

# SRS 4.2: who can view and download, for every visibility.
# "temporary_restricted" is an account an admin restricted to shared datasets (FR-29.3): it keeps
# Public (anyone may see it) and loses Domain.
EXPECTED = {
    P: {"anonymous": True, "student": True, "instructor": True, "temporary": True,
        "temporary_restricted": True, "shared": True, "owner": True, "admin": True},
    D: {"anonymous": False, "student": True, "instructor": True, "temporary": True,
        "temporary_restricted": False, "shared": True, "owner": True, "admin": True},
    V: {"anonymous": False, "student": False, "instructor": False, "temporary": False,
        "temporary_restricted": False, "shared": True, "owner": True, "admin": True},
}


@pytest.mark.parametrize("visibility", list(Visibility))
@pytest.mark.parametrize("who", ACTOR_NAMES)
@pytest.mark.parametrize("action", [Action.VIEW, Action.DOWNLOAD])
def test_visibility_matrix(visibility, who, action):
    decision = authorize(ACTORS[who], dataset(visibility), action, NOW)
    assert decision.allowed is EXPECTED[visibility][who]
    if not decision.allowed:
        assert decision.outcome == Outcome.NOT_FOUND and decision.http_status == 404


@pytest.mark.parametrize("visibility", list(Visibility))
@pytest.mark.parametrize("who", ACTOR_NAMES)
def test_helpers_agree_with_the_matrix(visibility, who):
    ds = dataset(visibility)
    assert can_view(ACTORS[who], ds, NOW) is EXPECTED[visibility][who]
    assert can_download(ACTORS[who], ds, NOW) is EXPECTED[visibility][who]


@pytest.mark.parametrize(
    "visibility, who, reason",
    [
        (P, "anonymous", Reason.PUBLIC),
        (P, "student", Reason.PUBLIC),
        (D, "student", Reason.DOMAIN_MEMBER),
        (D, "instructor", Reason.DOMAIN_MEMBER),
        (D, "temporary", Reason.TEMPORARY_MEMBER),
        (V, "shared", Reason.SHARED),
        (D, "shared", Reason.SHARED),
        (V, "owner", Reason.OWNER),
        (V, "admin", Reason.ADMIN),
    ],
)
def test_reasons(visibility, who, reason):
    assert authorize(ACTORS[who], dataset(visibility), Action.VIEW, NOW).reason == reason


@pytest.mark.parametrize("who", ["anonymous", "student", "instructor", "temporary", "temporary_restricted"])
def test_private_dataset_is_404_for_every_other_user(who):
    """F02: a Private dataset URL returns 404 (not 403) to other users, so its existence is not revealed."""
    decision = authorize(ACTORS[who], dataset(V), Action.VIEW, NOW)
    assert decision.http_status == 404 and decision.outcome != Outcome.FORBIDDEN


def test_instructors_have_no_automatic_access_to_private_datasets():
    private = dataset(V)
    assert not can_view(ACTORS["instructor"], private, NOW)
    assert not can_view(Actor("another_instructor", role=Role.INSTRUCTOR), private, NOW)


def test_student_shares_a_private_dataset_with_an_instructor():
    """F04 acceptance: the instructor can open it, another student gets 404."""
    instructor, other_student = ACTORS["instructor"], ACTORS["student"]
    before = dataset(V, shared_with=frozenset())
    assert not can_view(instructor, before, NOW)

    after = dataset(V, shared_with=frozenset({instructor.user_id}))
    assert can_view(instructor, after, NOW) and can_download(instructor, after, NOW)
    assert authorize(other_student, after, Action.VIEW, NOW).http_status == 404


def test_revoking_a_share_removes_access():
    shared = Actor("friend")
    assert can_view(shared, dataset(V, shared_with=frozenset({"friend"})), NOW)
    assert not can_view(shared, dataset(V, shared_with=frozenset()), NOW)


def test_sharing_with_one_user_does_not_open_the_dataset_to_others():
    ds = dataset(V, shared_with=frozenset({"friend"}))
    for who in ("anonymous", "student", "instructor", "temporary"):
        assert not can_view(ACTORS[who], ds, NOW)


def test_a_temporary_account_restricted_to_shared_datasets_still_sees_what_is_shared_with_it():
    restricted = ACTORS["temporary_restricted"]
    ds = dataset(D, shared_with=frozenset({restricted.user_id}))
    assert can_view(restricted, ds, NOW)
    assert not can_view(restricted, dataset(D), NOW)


def test_ownership_beats_visibility_whatever_it_is():
    owner = ACTORS["owner"]
    for visibility in Visibility:
        assert can_view(owner, dataset(visibility, shared_with=frozenset()), NOW)


def test_an_owner_who_is_also_listed_in_shares_is_still_the_owner():
    ds = dataset(V, shared_with=frozenset({OWNER_ID, SHARED_ID}))
    assert authorize(ACTORS["owner"], ds, Action.VIEW, NOW).reason == Reason.OWNER


@pytest.mark.parametrize("visibility", list(Visibility))
def test_ids_of_any_hashable_type_work(visibility):
    import uuid
    owner_id, friend_id = uuid.uuid4(), uuid.uuid4()
    ds = dataset(visibility, owner_id=owner_id, shared_with=frozenset({friend_id}))
    assert can_view(Actor(owner_id), ds, NOW)
    assert can_view(Actor(friend_id), ds, NOW)
    assert can_view(Actor(uuid.uuid4()), ds, NOW) is (visibility != V)


def test_account_type_enum_is_used_for_temporary_accounts():
    assert ACTORS["temporary"].account_type == AccountType.TEMPORARY
