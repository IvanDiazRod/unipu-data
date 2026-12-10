"""Role changes, quotas by role and the last-admin rule (F03), as pure rules."""
from datetime import UTC, datetime, timedelta

import pytest

from app.accounts import (
    GB, MB, Account, AccountSuspended, InvalidRole, LastAdmin, RoleSettings, TemporaryAccountRole,
    initial_role, normalize_email, parse_admin_emails, plan_role_change, plan_suspension,
    quota_after_role_change,
)
from app.permissions import AccountType, Actor, Forbidden, Role, Unauthenticated

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
SETTINGS = RoleSettings()
ADMIN = Actor("admin", role=Role.ADMIN)


def student(**changes):
    values = dict(user_id="student", role=Role.STUDENT, quota_bytes=500 * MB)
    values.update(changes)
    return Account(**values)


def admin_account(user_id="admin", **changes):
    values = dict(user_id=user_id, role=Role.ADMIN, quota_bytes=2 * GB)
    values.update(changes)
    return Account(**values)


def temporary(**changes):
    values = dict(user_id="guest", account_type=AccountType.TEMPORARY, quota_bytes=0)
    values.update(changes)
    return Account(**values)


# ---------------------------------------------------------------- ADMIN_EMAILS and default quotas
@pytest.mark.parametrize(
    "text, expected",
    [
        ("a@unipu.hr", {"a@unipu.hr"}),
        ("a@unipu.hr, B@UNIPU.hr;c@unipu.hr  d@unipu.hr", {"a@unipu.hr", "b@unipu.hr", "c@unipu.hr", "d@unipu.hr"}),
        ("  ", set()),
        ("", set()),
        (",,a@unipu.hr,,", {"a@unipu.hr"}),
    ],
)
def test_parse_admin_emails(text, expected):
    assert parse_admin_emails(text) == frozenset(expected)


def test_initial_role_comes_from_admin_emails():
    settings = RoleSettings(admin_emails=parse_admin_emails("boss@unipu.hr"))
    assert initial_role("boss@unipu.hr", AccountType.DOMAIN, settings) == Role.ADMIN
    assert initial_role("  BOSS@Unipu.HR ", AccountType.DOMAIN, settings) == Role.ADMIN
    assert initial_role("someone@unipu.hr", AccountType.DOMAIN, settings) == Role.STUDENT
    assert initial_role("boss@unipu.hr", AccountType.TEMPORARY, settings) == Role.STUDENT      # never for guests
    assert initial_role("boss@unipu.hr", AccountType.DOMAIN, RoleSettings()) == Role.STUDENT


def test_normalize_email():
    assert normalize_email("  Ana.Horvat@UNIPU.hr ") == "ana.horvat@unipu.hr"


def test_default_quotas():
    assert SETTINGS.default_quota(Role.STUDENT) == 500 * MB
    assert SETTINGS.default_quota(Role.INSTRUCTOR) == 2 * GB
    assert SETTINGS.default_quota(Role.ADMIN) == 2 * GB
    assert SETTINGS.default_quota(Role.STUDENT, AccountType.TEMPORARY) == 0         # view only (FR-26.1)


def test_quotas_are_configurable():
    settings = RoleSettings(student_quota_bytes=1 * GB, instructor_quota_bytes=10 * GB)
    assert settings.default_quota(Role.STUDENT) == GB and settings.default_quota(Role.INSTRUCTOR) == 10 * GB


# ---------------------------------------------------------------- who may change roles
def test_only_a_signed_in_administrator_may_change_roles():
    target = student()
    with pytest.raises(Unauthenticated):
        plan_role_change(Actor.anonymous(), target, "instructor", 2, now=NOW)
    for who in (Actor("s", role=Role.STUDENT), Actor("i", role=Role.INSTRUCTOR)):
        with pytest.raises(Forbidden):
            plan_role_change(who, target, "instructor", 2, now=NOW)


def test_an_admin_through_an_api_key_cannot_change_roles():
    with pytest.raises(Forbidden):
        plan_role_change(Actor("admin", role=Role.ADMIN, via_api_key=True), student(), "instructor", 2, now=NOW)


def test_a_suspended_admin_cannot_change_roles():
    with pytest.raises(Unauthenticated):                 # a suspended account acts as an anonymous visitor
        plan_role_change(Actor("admin", role=Role.ADMIN, suspended=True), student(), "instructor", 2, now=NOW)


# ---------------------------------------------------------------- the F03 acceptance criterion
def test_admin_promotes_a_student_to_instructor_and_the_quota_changes_accordingly():
    plan = plan_role_change(ADMIN, student(), "instructor", 2, SETTINGS, NOW)
    assert plan.changed and plan.old_role == Role.STUDENT and plan.new_role == Role.INSTRUCTOR
    assert plan.old_quota_bytes == 500 * MB and plan.new_quota_bytes == 2 * GB
    assert plan.audit.action == "role_change" and plan.audit.actor_id == "admin"
    assert plan.audit.target_id == "student"
    assert plan.audit.details == {"from": "student", "to": "instructor", "quota_from": 500 * MB, "quota_to": 2 * GB}


def test_the_last_admin_cannot_demote_themselves():
    only_admin = admin_account()
    with pytest.raises(LastAdmin) as error:
        plan_role_change(ADMIN, only_admin, "student", 1, SETTINGS, NOW)
    assert error.value.status_code == 409 and error.value.code == "last_admin"
    assert "last administrator" in error.value.message


# ---------------------------------------------------------------- all role transitions
ROLES = [Role.STUDENT, Role.INSTRUCTOR, Role.ADMIN]


@pytest.mark.parametrize("old", ROLES)
@pytest.mark.parametrize("new", ROLES)
def test_every_role_transition_with_other_admins_available(old, new):
    target = Account("target", role=old, quota_bytes=SETTINGS.default_quota(old))
    plan = plan_role_change(ADMIN, target, new, 3, SETTINGS, NOW)
    assert plan.changed is (old != new)
    assert plan.new_role == new
    assert plan.new_quota_bytes == SETTINGS.default_quota(new)
    assert (plan.audit is None) is (old == new)


@pytest.mark.parametrize("text", ["instructor", "Instructor", " INSTRUCTOR ", Role.INSTRUCTOR])
def test_role_names_are_accepted_in_any_case(text):
    assert plan_role_change(ADMIN, student(), text, 2, SETTINGS, NOW).new_role == Role.INSTRUCTOR


@pytest.mark.parametrize("bad", ["teacher", "", "root", None, 3])
def test_unknown_roles_are_rejected(bad):
    with pytest.raises(InvalidRole) as error:
        plan_role_change(ADMIN, student(), bad, 2, SETTINGS, NOW)
    assert error.value.status_code == 422 and error.value.error_payload()["error"]["code"] == "invalid_role"


def test_no_change_when_the_role_is_the_same():
    plan = plan_role_change(ADMIN, student(), "student", 1, SETTINGS, NOW)
    assert plan.changed is False and plan.audit is None and plan.new_quota_bytes == plan.old_quota_bytes


# ---------------------------------------------------------------- quotas follow the role, unless set by hand
def test_a_quota_set_by_hand_is_kept():
    custom = student(quota_bytes=1 * GB)                                  # an admin raised it (FR-26.1)
    plan = plan_role_change(ADMIN, custom, "instructor", 2, SETTINGS, NOW)
    assert plan.new_quota_bytes == 1 * GB
    custom_instructor = Account("i", role=Role.INSTRUCTOR, quota_bytes=5 * GB)
    assert plan_role_change(ADMIN, custom_instructor, "student", 2, SETTINGS, NOW).new_quota_bytes == 5 * GB


def test_demoting_an_instructor_with_data_keeps_the_data_and_flags_it():
    instructor = Account("i", role=Role.INSTRUCTOR, quota_bytes=2 * GB, used_bytes=1 * GB)
    plan = plan_role_change(ADMIN, instructor, "student", 2, SETTINGS, NOW)
    assert plan.new_quota_bytes == 500 * MB and plan.over_quota is True
    within = Account("i", role=Role.INSTRUCTOR, quota_bytes=2 * GB, used_bytes=100 * MB)
    assert plan_role_change(ADMIN, within, "student", 2, SETTINGS, NOW).over_quota is False


def test_quota_after_role_change_directly():
    assert quota_after_role_change(student(), Role.INSTRUCTOR, SETTINGS) == 2 * GB
    assert quota_after_role_change(student(quota_bytes=123), Role.INSTRUCTOR, SETTINGS) == 123


# ---------------------------------------------------------------- temporary accounts
@pytest.mark.parametrize("new_role", ["instructor", "admin"])
def test_temporary_accounts_stay_students(new_role):
    with pytest.raises(TemporaryAccountRole) as error:
        plan_role_change(ADMIN, temporary(), new_role, 2, SETTINGS, NOW)
    assert error.value.status_code == 422


def test_temporary_account_quota_is_not_touched_by_a_no_op():
    plan = plan_role_change(ADMIN, temporary(quota_bytes=100 * MB), "student", 2, SETTINGS, NOW)
    assert plan.changed is False and plan.new_quota_bytes == 100 * MB


# ---------------------------------------------------------------- suspended accounts
def test_a_suspended_account_cannot_become_an_administrator():
    with pytest.raises(AccountSuspended) as error:
        plan_role_change(ADMIN, student(suspended=True), "admin", 2, SETTINGS, NOW)
    assert error.value.status_code == 409


def test_a_suspended_account_can_still_become_an_instructor():
    assert plan_role_change(ADMIN, student(suspended=True), "instructor", 2, SETTINGS, NOW).changed


# ---------------------------------------------------------------- the last-admin rule in detail
@pytest.mark.parametrize("new_role", ["student", "instructor"])
def test_the_last_admin_cannot_lose_the_admin_role(new_role):
    with pytest.raises(LastAdmin):
        plan_role_change(ADMIN, admin_account(), new_role, 1, SETTINGS, NOW)


def test_the_last_admin_message_is_different_for_oneself_and_for_others():
    with pytest.raises(LastAdmin) as myself:
        plan_role_change(ADMIN, admin_account("admin"), "student", 1, SETTINGS, NOW)
    with pytest.raises(LastAdmin) as other:
        plan_role_change(ADMIN, admin_account("someone_else"), "student", 1, SETTINGS, NOW)
    assert myself.value.message.startswith("You are") and not other.value.message.startswith("You are")


@pytest.mark.parametrize("count", [2, 3, 10])
def test_an_admin_can_demote_themselves_when_others_remain(count):
    plan = plan_role_change(ADMIN, admin_account("admin"), "student", count, SETTINGS, NOW)
    assert plan.changed and plan.new_role == Role.STUDENT


def test_an_admin_can_demote_another_admin():
    assert plan_role_change(ADMIN, admin_account("other"), "student", 2, SETTINGS, NOW).changed


def test_a_suspended_admin_does_not_count_as_an_administrator():
    suspended_admin = admin_account("gone", suspended=True)
    assert plan_role_change(ADMIN, suspended_admin, "student", 1, SETTINGS, NOW).changed   # nobody is locked out
    with pytest.raises(LastAdmin):                      # the only ACTIVE admin cannot go, whatever else exists
        plan_role_change(ADMIN, admin_account("admin"), "student", 1, SETTINGS, NOW)


def test_an_inconsistent_count_is_treated_as_the_last_admin():
    with pytest.raises(LastAdmin):
        plan_role_change(ADMIN, admin_account("other"), "student", 0, SETTINGS, NOW)


def test_promoting_to_admin_never_hits_the_last_admin_rule():
    assert plan_role_change(ADMIN, student(), "admin", 1, SETTINGS, NOW).new_role == Role.ADMIN


# ---------------------------------------------------------------- suspension
def test_suspension_requires_an_administrator():
    with pytest.raises(Unauthenticated):
        plan_suspension(Actor.anonymous(), student(), True, 2, NOW)
    with pytest.raises(Forbidden):
        plan_suspension(Actor("s"), student(), True, 2, NOW)


def test_suspend_and_reactivate_leave_audit_entries():
    suspend = plan_suspension(ADMIN, student(), True, 2, NOW)
    assert suspend.changed and suspend.suspended and suspend.audit.action == "suspend"
    reactivate = plan_suspension(ADMIN, student(suspended=True), False, 2, NOW)
    assert reactivate.changed and reactivate.audit.action == "reactivate"
    assert plan_suspension(ADMIN, student(), False, 2, NOW).changed is False


def test_the_last_admin_cannot_be_suspended():
    with pytest.raises(LastAdmin):
        plan_suspension(ADMIN, admin_account("admin"), True, 1, NOW)
    with pytest.raises(LastAdmin):
        plan_suspension(ADMIN, admin_account("other"), True, 1, NOW)
    assert plan_suspension(ADMIN, admin_account("other"), True, 2, NOW).changed


def test_suspending_a_non_admin_needs_no_other_admin():
    assert plan_suspension(ADMIN, student(), True, 1, NOW).changed
    assert plan_suspension(ADMIN, Account("i", role=Role.INSTRUCTOR), True, 1, NOW).changed


def test_reactivating_the_last_admin_is_fine():
    assert plan_suspension(ADMIN, admin_account("admin", suspended=True), False, 0, NOW).changed


def test_error_payloads_follow_the_api_format():
    for error_class, status, code in ((LastAdmin, 409, "last_admin"), (TemporaryAccountRole, 422, "temporary_account_role"),
                                      (AccountSuspended, 409, "account_suspended"), (InvalidRole, 422, "invalid_role")):
        error = error_class()
        assert error.status_code == status and error.error_payload() == {"error": {"code": code, "message": error.message}}


def test_an_expired_session_has_no_power():
    expired = Actor("guest", account_type=AccountType.TEMPORARY, expires_at=NOW - timedelta(days=1))
    with pytest.raises(Unauthenticated):
        plan_role_change(expired, student(), "instructor", 2, SETTINGS, NOW)
