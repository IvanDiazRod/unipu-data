"""Who may do what besides viewing, and which HTTP status each denial gets (FR-2.3, FR-23.5)."""
import pytest
from permission_cases import ACTOR_NAMES, ACTORS, NOW, dataset

from app.permissions import (
    Action, Outcome, Visibility, authorize, require, Forbidden, NotFound, Unauthenticated,
)

A = Action
PUBLIC, PRIVATE = Visibility.PUBLIC, Visibility.PRIVATE

# Which of the actors may perform each action on a dataset they can see (SRS 11 API table).
ALLOWED = {
    A.VIEW: set(ACTOR_NAMES),
    A.DOWNLOAD: set(ACTOR_NAMES),
    A.REPORT: set(ACTOR_NAMES) - {"anonymous"},                       # any signed-in user
    A.EDIT: {"owner"},
    A.MANAGE_SHARES: {"owner"},
    A.MANAGE_NOTEBOOKS: {"owner"},                                    # "only the dataset's uploader" (FR-23)
    A.UPLOAD_VERSION: {"owner"},
    A.DELETE: {"owner", "admin"},
    A.DELETE_VERSION: {"owner", "admin"},                             # FR-8.2
    A.RERUN_PROFILING: {"owner", "admin"},                            # FR-P.2
    A.MODERATE: {"admin"},
    A.TRANSFER: {"admin"},
}


def expected_outcome(action, who):
    if who in ALLOWED[action]:
        return Outcome.ALLOW
    return Outcome.UNAUTHENTICATED if who == "anonymous" else Outcome.FORBIDDEN


@pytest.mark.parametrize("action", list(ALLOWED))
@pytest.mark.parametrize("who", ACTOR_NAMES)
def test_actions_on_a_public_dataset(action, who):
    decision = authorize(ACTORS[who], dataset(PUBLIC), action, NOW)
    assert decision.outcome == expected_outcome(action, who), (action, who, decision)


@pytest.mark.parametrize("action", list(Action))
@pytest.mark.parametrize("who", ["anonymous", "student", "instructor", "temporary", "temporary_restricted"])
def test_everything_is_404_on_a_private_dataset_you_cannot_see(action, who):
    """FR-2.3 / FR-23.5: not even the existence of the dataset is revealed, whatever the action."""
    decision = authorize(ACTORS[who], dataset(PRIVATE), action, NOW)
    assert decision.outcome == Outcome.NOT_FOUND and decision.http_status == 404


@pytest.mark.parametrize("action", [a for a in Action if a != Action.RESTORE])
def test_a_shared_user_can_view_but_not_change_a_private_dataset(action):
    decision = authorize(ACTORS["shared"], dataset(PRIVATE), action, NOW)
    if action in (A.VIEW, A.DOWNLOAD, A.REPORT):
        assert decision.allowed
    else:
        assert decision.outcome == Outcome.FORBIDDEN and decision.http_status == 403


def test_notebook_links_follow_fr_23_5():
    """404 for datasets the user cannot view, 403 for datasets they can view but do not own."""
    private, public = dataset(PRIVATE), dataset(PUBLIC)
    assert authorize(ACTORS["student"], private, A.MANAGE_NOTEBOOKS, NOW).http_status == 404
    assert authorize(ACTORS["student"], public, A.MANAGE_NOTEBOOKS, NOW).http_status == 403
    assert authorize(ACTORS["shared"], private, A.MANAGE_NOTEBOOKS, NOW).http_status == 403
    assert authorize(ACTORS["owner"], private, A.MANAGE_NOTEBOOKS, NOW).allowed
    assert authorize(ACTORS["admin"], public, A.MANAGE_NOTEBOOKS, NOW).http_status == 403
    assert authorize(ACTORS["anonymous"], public, A.MANAGE_NOTEBOOKS, NOW).http_status == 401


@pytest.mark.parametrize("who", ACTOR_NAMES)
def test_restore_needs_a_deleted_dataset(who):
    assert authorize(ACTORS[who], dataset(PUBLIC), A.RESTORE, NOW).outcome == Outcome.NOT_FOUND


def test_string_actions_are_accepted_and_unknown_ones_rejected():
    assert authorize(ACTORS["owner"], dataset(PUBLIC), "edit", NOW).allowed
    with pytest.raises(ValueError):
        authorize(ACTORS["owner"], dataset(PUBLIC), "fly", NOW)


def test_every_action_has_a_rule():
    from app.permissions import RULES
    assert set(RULES) == set(Action)


def test_require_raises_the_right_error():
    with pytest.raises(NotFound):
        require(ACTORS["student"], dataset(PRIVATE), A.VIEW, NOW)
    with pytest.raises(Forbidden):
        require(ACTORS["student"], dataset(PUBLIC), A.EDIT, NOW)
    with pytest.raises(Unauthenticated):
        require(ACTORS["anonymous"], dataset(PUBLIC), A.EDIT, NOW)
    assert require(ACTORS["owner"], dataset(PRIVATE), A.EDIT, NOW).allowed


def test_error_payloads_follow_the_api_error_format():
    for error, status, code in ((NotFound(), 404, "not_found"), (Forbidden(), 403, "forbidden"),
                                (Unauthenticated(), 401, "unauthenticated")):
        payload = error.error_payload()
        assert error.status_code == status
        assert payload == {"error": {"code": code, "message": error.message}}


def test_not_found_for_a_private_dataset_is_identical_to_not_found_for_a_missing_one():
    """The two responses must be indistinguishable, otherwise the existence leaks."""
    from app.permissions import dataset_not_found
    with pytest.raises(NotFound) as private_case:
        require(ACTORS["student"], dataset(PRIVATE), A.VIEW, NOW)
    missing = dataset_not_found()
    assert private_case.value.error_payload() == missing.error_payload()
    assert private_case.value.status_code == missing.status_code == 404
    message = missing.message.lower()
    assert "private" not in message and "permission" not in message and "exist" not in message


def test_decisions_report_the_action():
    assert authorize(ACTORS["owner"], dataset(PUBLIC), A.EDIT, NOW).action == A.EDIT


def test_http_status_of_every_outcome():
    from app.permissions import Decision, Reason
    mapping = {Outcome.ALLOW: 200, Outcome.NOT_FOUND: 404, Outcome.FORBIDDEN: 403, Outcome.UNAUTHENTICATED: 401}
    for outcome, status in mapping.items():
        assert Decision(outcome, Reason.OWNER, A.VIEW).http_status == status
