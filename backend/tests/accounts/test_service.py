"""RoleService: the rules inside a transaction, stale sessions, rollback and concurrency."""
import threading
from datetime import UTC, datetime

import pytest

from app.accounts import (
    GB, MB, Account, AuditEntry, InMemoryUserStore, LastAdmin, RoleService, RoleSettings,
)
from app.permissions import Actor, Forbidden, NotFound, Role, Unauthenticated

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


def admin(user_id):
    return Actor(user_id, role=Role.ADMIN)


def accounts(*admin_ids, students=("s1",), suspended_admins=()):
    result = [Account(a, Role.ADMIN, quota_bytes=2 * GB) for a in admin_ids]
    result += [Account(a, Role.ADMIN, suspended=True, quota_bytes=2 * GB) for a in suspended_admins]
    result += [Account(s, Role.STUDENT, quota_bytes=500 * MB) for s in students]
    return result


def active_admins(store):
    return [a.user_id for a in store.users.values() if a.role == Role.ADMIN and not a.suspended]


# ---------------------------------------------------------------- happy path and refusals
def test_change_role_saves_the_role_the_quota_and_an_audit_entry():
    store = InMemoryUserStore(accounts("a1"))
    plan = RoleService(store).change_role(admin("a1"), "s1", "instructor", NOW)
    assert plan.changed
    saved = store.users["s1"]
    assert saved.role == Role.INSTRUCTOR and saved.quota_bytes == 2 * GB
    assert store.audit == [AuditEntry("a1", "role_change", "user", "s1",
                                      {"from": "student", "to": "instructor", "quota_from": 500 * MB,
                                       "quota_to": 2 * GB})]


def test_no_change_means_no_write_and_no_audit():
    store = InMemoryUserStore(accounts("a1"))
    RoleService(store).change_role(admin("a1"), "s1", "student", NOW)
    assert store.audit == [] and store.users["s1"].role == Role.STUDENT


def test_the_last_admin_cannot_demote_themselves_through_the_service():
    store = InMemoryUserStore(accounts("a1"))
    with pytest.raises(LastAdmin):
        RoleService(store).change_role(admin("a1"), "a1", "student", NOW)
    assert store.users["a1"].role == Role.ADMIN and store.audit == []


def test_an_admin_can_step_down_when_another_active_admin_exists():
    store = InMemoryUserStore(accounts("a1", "a2"))
    RoleService(store).change_role(admin("a1"), "a1", "student", NOW)
    assert active_admins(store) == ["a2"]
    with pytest.raises(LastAdmin):                               # now a2 is the last one
        RoleService(store).change_role(admin("a2"), "a2", "student", NOW)
    assert active_admins(store) == ["a2"]


def test_a_suspended_admin_does_not_protect_the_active_one():
    store = InMemoryUserStore(accounts("a1", suspended_admins=("a2",)))
    with pytest.raises(LastAdmin):
        RoleService(store).change_role(admin("a1"), "a1", "student", NOW)


def test_suspension_through_the_service():
    store = InMemoryUserStore(accounts("a1"))
    service = RoleService(store)
    assert service.set_suspended(admin("a1"), "s1", True, NOW).changed and store.users["s1"].suspended
    with pytest.raises(LastAdmin):
        service.set_suspended(admin("a1"), "a1", True, NOW)
    assert not store.users["a1"].suspended
    service.set_suspended(admin("a1"), "s1", False, NOW)
    assert [e.action for e in store.audit] == ["suspend", "reactivate"]


def test_unknown_target_is_not_found_for_admins_and_forbidden_for_everyone_else():
    store = InMemoryUserStore(accounts("a1"))
    service = RoleService(store)
    with pytest.raises(NotFound):
        service.change_role(admin("a1"), "nobody", "instructor", NOW)
    with pytest.raises(Forbidden):                               # a non-admin learns nothing about user ids
        service.change_role(Actor("s1"), "nobody", "instructor", NOW)
    with pytest.raises(Unauthenticated):
        service.change_role(Actor.anonymous(), "nobody", "instructor", NOW)


def test_custom_settings_reach_the_quota_calculation():
    store = InMemoryUserStore(accounts("a1"))
    service = RoleService(store, RoleSettings(instructor_quota_bytes=7 * GB))
    service.change_role(admin("a1"), "s1", "instructor", NOW)
    assert store.users["s1"].quota_bytes == 7 * GB


# ---------------------------------------------------------------- stale sessions and rollback
def test_a_session_of_an_admin_who_was_demoted_has_no_power():
    store = InMemoryUserStore(accounts("a1", "a2"))
    stale_session = admin("a2")                                  # the request still says admin ...
    RoleService(store).change_role(admin("a1"), "a2", "student", NOW)       # ... but a2 was just demoted
    with pytest.raises(Forbidden):
        RoleService(store).change_role(stale_session, "s1", "instructor", NOW)
    assert store.users["s1"].role == Role.STUDENT


def test_a_session_of_a_suspended_admin_has_no_power():
    store = InMemoryUserStore(accounts("a1", "a2"))
    RoleService(store).set_suspended(admin("a1"), "a2", True, NOW)
    with pytest.raises(Unauthenticated):
        RoleService(store).change_role(admin("a2"), "s1", "instructor", NOW)


def test_a_session_of_a_deleted_user_has_no_power():
    store = InMemoryUserStore(accounts("a1"))
    with pytest.raises(Unauthenticated):
        RoleService(store).change_role(admin("ghost"), "s1", "instructor", NOW)


def test_a_failed_write_is_rolled_back():
    class FailingAudit(InMemoryUserStore):
        def add_audit(self, entry):
            raise RuntimeError("audit table unavailable")

    store = FailingAudit(accounts("a1"))
    with pytest.raises(RuntimeError):
        RoleService(store).change_role(admin("a1"), "s1", "instructor", NOW)
    assert store.users["s1"].role == Role.STUDENT and store.users["s1"].quota_bytes == 500 * MB


# ---------------------------------------------------------------- concurrency
def run_in_parallel(jobs):
    barrier = threading.Barrier(len(jobs))
    outcomes = [None] * len(jobs)

    def worker(index, job):
        barrier.wait()
        try:
            job()
            outcomes[index] = "ok"
        except LastAdmin:
            outcomes[index] = "last_admin"
        except Forbidden:
            outcomes[index] = "forbidden"        # the loser of the race is no longer an admin when its turn comes
        except Unauthenticated:
            outcomes[index] = "unauthenticated"  # ... or it was suspended meanwhile and acts as a visitor

    threads = [threading.Thread(target=worker, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


def two_admins_demote_each_other(safe, rounds):
    zero_admin_rounds = 0
    for _ in range(rounds):
        store = InMemoryUserStore(accounts("a1", "a2"), safe=safe, delay=0.003)
        service = RoleService(store)
        outcomes = run_in_parallel([
            lambda: service.change_role(admin("a1"), "a2", "student", NOW),
            lambda: service.change_role(admin("a2"), "a1", "student", NOW),
        ])
        if not active_admins(store):
            zero_admin_rounds += 1
        else:
            assert outcomes.count("ok") == 1 and None not in outcomes      # exactly one of the two wins
    return zero_admin_rounds


def test_two_admins_demoting_each_other_never_leave_zero_admins():
    assert two_admins_demote_each_other(safe=True, rounds=25) == 0


def test_without_the_lock_the_race_really_happens():
    """If the SQL forgot `FOR UPDATE` the platform would end up with no administrator: the stress
    test above is able to see that, so a passing result there means something."""
    assert two_admins_demote_each_other(safe=False, rounds=25) > 0


def test_three_admins_demoting_the_others_at_once_always_leave_one():
    for _ in range(15):
        store = InMemoryUserStore(accounts("a1", "a2", "a3"), delay=0.002)
        service = RoleService(store)
        jobs = [lambda me=me, other=other: service.change_role(admin(me), other, "student", NOW)
                for me, other in (("a1", "a2"), ("a2", "a3"), ("a3", "a1"))]
        run_in_parallel(jobs)
        assert len(active_admins(store)) >= 1


def test_two_admins_suspending_each_other_never_leave_zero_active_admins():
    for _ in range(15):
        store = InMemoryUserStore(accounts("a1", "a2"), delay=0.002)
        service = RoleService(store)
        run_in_parallel([
            lambda: service.set_suspended(admin("a1"), "a2", True, NOW),
            lambda: service.set_suspended(admin("a2"), "a1", True, NOW),
        ])
        assert len(active_admins(store)) == 1


def test_many_parallel_promotions_all_succeed():
    students = tuple(f"s{i}" for i in range(8))
    store = InMemoryUserStore(accounts("a1", students=students), delay=0.001)
    service = RoleService(store)
    outcomes = run_in_parallel([lambda s=s: service.change_role(admin("a1"), s, "instructor", NOW) for s in students])
    assert outcomes == ["ok"] * 8 and all(store.users[s].role == Role.INSTRUCTOR for s in students)
    assert len(store.audit) == 8
