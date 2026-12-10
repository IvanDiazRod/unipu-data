"""Users in the database and the SQL UserStore: creation, handles, quotas, roles, and concurrency. SQLite and PostgreSQL."""
import threading
from datetime import UTC, datetime, timedelta

import pytest
from dbsupport import BACKENDS, NOW, add_user, database

from app.accounts import (
    GB, MB, AuditEntry, InvalidRole, LastAdmin, RoleService, RoleSettings, TemporaryAccountRole, parse_admin_emails,
)
from app.db import IntegrityError
from app.db.audit import add_audit, recent_audit
from app.db.users import (
    AccountAlreadyExists, HandleTaken, InvalidHandle, SqlUserStore, Users,
)
from app.permissions import AccountType, Actor, Forbidden, NotFound, Role, Unauthenticated

SETTINGS = RoleSettings(admin_emails=parse_admin_emails("boss@unipu.hr"))
USERS = Users(SETTINGS)
LATER = NOW + timedelta(days=30)


def admin(user_id):
    return Actor(user_id, role=Role.ADMIN)


# ---------------------------------------------------------------- creating users
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_new_account_gets_the_role_quota_and_handle_it_should(backend):
    with database(backend) as db, db.transaction() as tx:
        ana = USERS.create(tx, email="Ana.Horvat@UNIPU.hr", now=NOW, display_name="Ana Horvat", google_sub="g-1")
        boss = USERS.create(tx, email="boss@unipu.hr", now=NOW)
    assert ana.email == "ana.horvat@unipu.hr" and ana.handle == "ana-horvat" and ana.display_name == "Ana Horvat"
    assert ana.role == Role.STUDENT and ana.quota_bytes == 500 * MB and ana.used_bytes == 0
    assert ana.account_type == AccountType.DOMAIN and not ana.suspended and ana.expires_at is None
    assert ana.created_at == NOW and ana.last_seen_at is None and ana.google_sub == "g-1" and len(ana.id) == 32
    assert boss.role == Role.ADMIN and boss.quota_bytes == 2 * GB               # ADMIN_EMAILS, only at creation


@pytest.mark.parametrize("backend", BACKENDS)
def test_temporary_accounts_are_students_with_no_quota_and_need_an_expiry(backend):
    with database(backend) as db, db.transaction() as tx:
        guest = USERS.create(tx, email="boss@unipu.hr".replace("unipu.hr", "example.org"), now=NOW,
                             account_type=AccountType.TEMPORARY, expires_at=LATER, restricted_to_shared=True,
                             upload_allowed=False)
        with pytest.raises(ValueError):
            USERS.create(tx, email="x@example.org", now=NOW, account_type=AccountType.TEMPORARY)
    assert guest.role == Role.STUDENT and guest.quota_bytes == 0 and guest.expires_at == LATER
    assert guest.restricted_to_shared and not guest.upload_allowed


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_admin_email_never_makes_a_guest_an_admin(backend):
    settings = RoleSettings(admin_emails=parse_admin_emails("friend@example.org"))
    with database(backend) as db, db.transaction() as tx:
        guest = Users(settings).create(tx, email="friend@example.org", now=NOW, account_type=AccountType.TEMPORARY,
                                       expires_at=LATER)
    assert guest.role == Role.STUDENT


@pytest.mark.parametrize("backend", BACKENDS)
def test_handles_are_made_from_the_email_and_numbered_when_taken(backend):
    with database(backend) as db, db.transaction() as tx:
        handles = [USERS.create(tx, email=e, now=NOW).handle for e in
                   ("ana.horvat@unipu.hr", "ana.horvat+x@unipu.hr", "Ana.Horvat@UNIPU.hr.example.org",
                    "admin@unipu.hr", "a@unipu.hr", "Đurđica.Šarić@unipu.hr")]
    assert handles == ["ana-horvat", "ana-horvat-2", "ana-horvat-3", "admin-1", "a-user", "djurdjica-saric"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_explicit_handle_is_checked(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            USERS.create(tx, email="a@unipu.hr", now=NOW, handle="ana")
        for handle, error in (("ab", InvalidHandle), ("Bad Handle", InvalidHandle), ("admin", InvalidHandle),
                              ("ana", HandleTaken), ("ANA", HandleTaken)):
            with pytest.raises(error):
                with db.transaction() as tx:
                    USERS.create(tx, email="b@unipu.hr", now=NOW, handle=handle)


@pytest.mark.parametrize("backend", BACKENDS)
def test_duplicate_accounts_are_refused(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            USERS.create(tx, email="ana@unipu.hr", now=NOW, google_sub="g-1")
        for email, sub in (("ANA@unipu.hr", None), ("other@unipu.hr", "g-1")):
            with pytest.raises(AccountAlreadyExists) as error:
                with db.transaction() as tx:
                    USERS.create(tx, email=email, now=NOW, google_sub=sub)
            assert error.value.status_code == 409 and error.value.code == "account_exists"


@pytest.mark.parametrize("backend", BACKENDS)
def test_losing_a_race_for_a_handle_picks_the_next_one_without_breaking_the_transaction(backend):
    """The check says 'free', then the insert finds it taken: in PostgreSQL that error would abort the whole
    transaction unless it happens inside a savepoint."""
    class Blind(Users):
        blind_once = True

        def by_handle(self, tx, handle):
            if self.blind_once and handle == "ana-horvat":
                Blind.blind_once = False
                return None                                      # pretend nobody has it
            return super().by_handle(tx, handle)

    with database(backend) as db, db.transaction() as tx:
        USERS.create(tx, email="ana.horvat@unipu.hr", now=NOW)
        second = Blind(SETTINGS).create(tx, email="ana.horvat@example.org", now=NOW)
        assert second.handle == "ana-horvat-2"
        assert USERS.create(tx, email="someone@unipu.hr", now=NOW).handle == "someone"        # the transaction still works


# ---------------------------------------------------------------- reading
@pytest.mark.parametrize("backend", BACKENDS)
def test_lookups_ignore_case_and_return_none_when_missing(backend):
    with database(backend) as db, db.transaction() as tx:
        ana = USERS.create(tx, email="ana@unipu.hr", now=NOW, google_sub="g-1")
        assert USERS.get(tx, ana.id) == USERS.by_email(tx, "  ANA@Unipu.HR ") == USERS.by_handle(tx, "ANA") == USERS.by_google_sub(tx, "g-1")
        assert USERS.get(tx, "nope") is None and USERS.by_email(tx, "x@y.hr") is None
        assert USERS.by_handle(tx, "nope") is None and USERS.by_google_sub(tx, "nope") is None


@pytest.mark.parametrize("backend", BACKENDS)
def test_records_become_the_snapshots_the_rules_use(backend):
    with database(backend) as db, db.transaction() as tx:
        guest = USERS.create(tx, email="g@example.org", now=NOW, account_type=AccountType.TEMPORARY, expires_at=LATER,
                             restricted_to_shared=True)
        tx.execute("UPDATE users SET suspended = :s, used_bytes = 123 WHERE id = :id", {"s": True, "id": guest.id})
        record = USERS.get(tx, guest.id)
    actor, account = record.to_actor(via_api_key=True), record.to_account()
    assert actor == Actor(guest.id, Role.STUDENT, AccountType.TEMPORARY, True, LATER, True, True, True)
    assert account.user_id == guest.id and account.suspended and account.used_bytes == 123 and account.quota_bytes == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_touch_sets_the_last_seen_time(backend):
    with database(backend) as db, db.transaction() as tx:
        user = USERS.create(tx, email="a@unipu.hr", now=NOW)
        USERS.touch(tx, user.id, LATER)
        assert USERS.get(tx, user.id).last_seen_at == LATER


# ---------------------------------------------------------------- quota
@pytest.mark.parametrize("backend", BACKENDS)
def test_reserving_bytes_respects_the_quota_exactly(backend):
    with database(backend) as db, db.transaction() as tx:
        user = USERS.create(tx, email="a@unipu.hr", now=NOW)                       # 500 MB
        assert USERS.reserve_bytes(tx, user.id, 400 * MB) is True
        assert USERS.reserve_bytes(tx, user.id, 101 * MB) is False                 # would be 501 MB
        assert USERS.get(tx, user.id).used_bytes == 400 * MB
        assert USERS.reserve_bytes(tx, user.id, 100 * MB) is True                  # exactly full
        assert USERS.reserve_bytes(tx, user.id, 1) is False and USERS.reserve_bytes(tx, user.id, 0) is True
        assert USERS.reserve_bytes(tx, "nobody", 1) is False
        with pytest.raises(ValueError):
            USERS.reserve_bytes(tx, user.id, -1)


@pytest.mark.parametrize("backend", BACKENDS)
def test_releasing_bytes_never_goes_below_zero(backend):
    with database(backend) as db, db.transaction() as tx:
        user = USERS.create(tx, email="a@unipu.hr", now=NOW)
        USERS.reserve_bytes(tx, user.id, 10 * MB)
        USERS.release_bytes(tx, user.id, 4 * MB)
        assert USERS.get(tx, user.id).used_bytes == 6 * MB
        USERS.release_bytes(tx, user.id, 999 * MB)
        assert USERS.get(tx, user.id).used_bytes == 0
        with pytest.raises(ValueError):
            USERS.release_bytes(tx, user.id, -5)


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_guest_with_no_quota_cannot_store_anything(backend):
    with database(backend) as db, db.transaction() as tx:
        guest = USERS.create(tx, email="g@example.org", now=NOW, account_type=AccountType.TEMPORARY, expires_at=LATER)
        assert USERS.reserve_bytes(tx, guest.id, 1) is False


@pytest.mark.parametrize("backend", BACKENDS)
def test_parallel_uploads_can_never_exceed_the_quota(backend):
    """Twenty uploads of 100 MB at once against a 500 MB quota: exactly five fit."""
    with database(backend) as db:
        with db.transaction() as tx:
            user = USERS.create(tx, email="a@unipu.hr", now=NOW)
        barrier, results = threading.Barrier(20), []

        def upload():
            barrier.wait()
            with db.transaction() as tx:
                results.append(USERS.reserve_bytes(tx, user.id, 100 * MB))

        threads = [threading.Thread(target=upload) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        with db.transaction() as tx:
            assert USERS.get(tx, user.id).used_bytes == 500 * MB
        assert results.count(True) == 5 and results.count(False) == 15


# ---------------------------------------------------------------- the audit log
@pytest.mark.parametrize("backend", BACKENDS)
def test_audit_entries_are_stored_and_listed_newest_first(backend):
    with database(backend) as db, db.transaction() as tx:
        add_audit(tx, AuditEntry("a1", "role_change", "user", "u1", {"from": "student", "to": "instructor", "ž": "Đ"}), NOW)
        add_audit(tx, AuditEntry("a1", "suspend", "user", "u2", {}), NOW + timedelta(minutes=1))
        add_audit(tx, AuditEntry("a2", "role_change", "user", "u1", {"n": 1}), NOW + timedelta(minutes=2))
        everything = recent_audit(tx)
        assert [e.action for e in everything] == ["role_change", "suspend", "role_change"]
        assert everything[0].details == {"n": 1} and everything[2].details["ž"] == "Đ" and everything[2].created_at == NOW
        assert [e.actor_id for e in recent_audit(tx, target_id="u1")] == ["a2", "a1"]
        assert [e.action for e in recent_audit(tx, actor_id="a1")] == ["suspend", "role_change"]
        assert len(recent_audit(tx, limit=2)) == 2 and recent_audit(tx, target_type="dataset") == []


# ---------------------------------------------------------------- the SQL UserStore
def sql_service(db):
    return RoleService(SqlUserStore(db, clock=lambda: NOW), SETTINGS)


def seed(db, *admin_ids, students=("s1",)):
    with db.transaction() as tx:
        for user_id in admin_ids:
            add_user(tx, user_id, role="admin", quota_bytes=2 * GB)
        for user_id in students:
            add_user(tx, user_id)


def roles(db):
    with db.transaction() as tx:
        return {r["id"]: (r["role"], bool(r["suspended"])) for r in tx.all("SELECT id, role, suspended FROM users")}


@pytest.mark.parametrize("backend", BACKENDS)
def test_change_role_saves_role_quota_and_audit(backend):
    with database(backend) as db:
        seed(db, "a1")
        plan = sql_service(db).change_role(admin("a1"), "s1", "instructor", NOW)
        assert plan.changed
        with db.transaction() as tx:
            row = tx.one("SELECT role, quota_bytes FROM users WHERE id = 's1'")
            assert (row["role"], row["quota_bytes"]) == ("instructor", 2 * GB)
            [entry] = recent_audit(tx)
        assert (entry.actor_id, entry.action, entry.target_id) == ("a1", "role_change", "s1")
        assert entry.details == {"from": "student", "to": "instructor", "quota_from": 500 * MB, "quota_to": 2 * GB}
        assert entry.created_at == NOW


@pytest.mark.parametrize("backend", BACKENDS)
def test_nothing_is_written_when_nothing_changes(backend):
    with database(backend) as db:
        seed(db, "a1")
        sql_service(db).change_role(admin("a1"), "s1", "student", NOW)
        with db.transaction() as tx:
            assert recent_audit(tx) == []


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_rules_apply_through_the_database(backend):
    with database(backend) as db:
        seed(db, "a1", students=("s1", "s2"))
        service = sql_service(db)
        with pytest.raises(LastAdmin):
            service.change_role(admin("a1"), "a1", "student", NOW)
        with pytest.raises(LastAdmin):
            service.set_suspended(admin("a1"), "a1", True, NOW)
        with pytest.raises(InvalidRole):
            service.change_role(admin("a1"), "s1", "teacher", NOW)
        with pytest.raises(Forbidden):
            service.change_role(Actor("s2"), "s1", "instructor", NOW)
        with pytest.raises(NotFound):
            service.change_role(admin("a1"), "ghost", "instructor", NOW)
        with pytest.raises(Unauthenticated):
            service.change_role(Actor.anonymous(), "s1", "instructor", NOW)
        assert roles(db)["a1"] == ("admin", False) and roles(db)["s1"] == ("student", False)


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_guest_cannot_be_promoted_and_a_suspended_account_cannot_become_admin(backend):
    with database(backend) as db:
        seed(db, "a1")
        with db.transaction() as tx:
            add_user(tx, "guest", account_type="temporary", expires_at=LATER, quota_bytes=0)
            add_user(tx, "banned", suspended=True)
        with pytest.raises(TemporaryAccountRole):
            sql_service(db).change_role(admin("a1"), "guest", "instructor", NOW)
        with pytest.raises(Exception) as error:
            sql_service(db).change_role(admin("a1"), "banned", "admin", NOW)
        assert error.value.code == "account_suspended"


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_session_of_an_admin_demoted_a_moment_ago_has_no_power(backend):
    with database(backend) as db:
        seed(db, "a1", "a2")
        service = sql_service(db)
        stale = admin("a2")
        service.change_role(admin("a1"), "a2", "student", NOW)
        with pytest.raises(Forbidden):
            service.change_role(stale, "s1", "instructor", NOW)
        assert roles(db)["s1"][0] == "student"


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_failure_while_writing_rolls_everything_back(backend):
    class AuditDown(SqlUserStore):
        def add_audit(self, entry):
            raise RuntimeError("audit table unavailable")

    with database(backend) as db:
        seed(db, "a1")
        with pytest.raises(RuntimeError):
            RoleService(AuditDown(db), SETTINGS).change_role(admin("a1"), "s1", "instructor", NOW)
        assert roles(db)["s1"] == ("student", False)
        with db.transaction() as tx:
            assert tx.scalar("SELECT quota_bytes FROM users WHERE id = 's1'") == 500 * MB


@pytest.mark.parametrize("backend", BACKENDS)
def test_saving_a_role_never_overwrites_the_bytes_an_upload_just_counted(backend):
    with database(backend) as db:
        seed(db, "a1")
        store = SqlUserStore(db, clock=lambda: NOW)
        with store.transaction():
            stale = store.get("s1")                                       # read: used_bytes = 0
            store._tx().execute("UPDATE users SET used_bytes = 77 WHERE id = 's1'")      # an upload counts bytes meanwhile
            store.save(stale.__class__(stale.user_id, Role.INSTRUCTOR, stale.account_type, False, 2 * GB, stale.used_bytes))
        with db.transaction() as tx:
            row = tx.one("SELECT role, used_bytes FROM users WHERE id = 's1'")
        assert (row["role"], row["used_bytes"]) == ("instructor", 77)


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_store_can_only_be_used_inside_a_transaction_and_not_nested(backend):
    with database(backend) as db:
        store = SqlUserStore(db)
        for call in (lambda: store.get("x"), store.count_active_admins):
            with pytest.raises(RuntimeError):
                call()
        with store.transaction():
            with pytest.raises(RuntimeError):
                with store.transaction():
                    pass
        with pytest.raises(LookupError):
            with store.transaction():
                store.save(store.get("s1") or __import__("app.accounts", fromlist=["Account"]).Account("ghost"))


@pytest.mark.parametrize("backend", BACKENDS)
def test_active_admins_are_counted_without_the_suspended_ones(backend):
    with database(backend) as db:
        seed(db, "a1", "a2")
        with db.transaction() as tx:
            add_user(tx, "a3", role="admin", suspended=True)
            assert USERS.active_admin_count(tx) == 2
        store = SqlUserStore(db)
        with store.transaction():
            assert store.count_active_admins() == 2


# ---------------------------------------------------------------- concurrency (the point of the lock)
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
            outcomes[index] = "forbidden"
        except Unauthenticated:
            outcomes[index] = "unauthenticated"
        except Exception as error:                      # noqa: BLE001  anything else must fail the test below
            outcomes[index] = f"error: {error!r}"

    threads = [threading.Thread(target=worker, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


def active_admins(db):
    return sorted(i for i, (role, suspended) in roles(db).items() if role == "admin" and not suspended)


@pytest.mark.parametrize("backend", BACKENDS)
def test_two_admins_demoting_each_other_never_leave_zero_admins(backend):
    with database(backend) as db:
        service = sql_service(db)
        for _ in range(20):
            seed(db, "a1", "a2", students=()) if not roles(db) else None
            with db.transaction() as tx:
                tx.execute("UPDATE users SET role = 'admin', suspended = :s", {"s": False})
            outcomes = run_in_parallel([lambda: service.change_role(admin("a1"), "a2", "student", NOW),
                                        lambda: service.change_role(admin("a2"), "a1", "student", NOW)])
            assert len(active_admins(db)) == 1, outcomes
            assert outcomes.count("ok") == 1 and all(o in ("ok", "forbidden", "last_admin") for o in outcomes), outcomes


@pytest.mark.parametrize("backend", BACKENDS)
def test_two_admins_suspending_each_other_never_leave_zero_active_admins(backend):
    with database(backend) as db:
        seed(db, "a1", "a2", students=())
        service = sql_service(db)
        for _ in range(20):
            with db.transaction() as tx:
                tx.execute("UPDATE users SET suspended = :s", {"s": False})
            outcomes = run_in_parallel([lambda: service.set_suspended(admin("a1"), "a2", True, NOW),
                                        lambda: service.set_suspended(admin("a2"), "a1", True, NOW)])
            assert len(active_admins(db)) == 1, outcomes
            assert outcomes.count("ok") == 1, outcomes


@pytest.mark.parametrize("backend", BACKENDS)
def test_three_admins_removing_the_others_at_once_always_leave_one(backend):
    with database(backend) as db:
        seed(db, "a1", "a2", "a3", students=())
        service = sql_service(db)
        for _ in range(15):
            with db.transaction() as tx:
                tx.execute("UPDATE users SET role = 'admin'")
            outcomes = run_in_parallel([
                lambda: service.change_role(admin("a1"), "a2", "student", NOW),
                lambda: service.change_role(admin("a2"), "a3", "student", NOW),
                lambda: service.change_role(admin("a3"), "a1", "student", NOW)])
            assert len(active_admins(db)) >= 1 and not [o for o in outcomes if o.startswith("error")], outcomes


@pytest.mark.parametrize("backend", BACKENDS)
def test_many_parallel_promotions_all_succeed_and_are_all_audited(backend):
    students = tuple(f"s{i}" for i in range(10))
    with database(backend) as db:
        seed(db, "a1", students=students)
        service = sql_service(db)
        outcomes = run_in_parallel([lambda s=s: service.change_role(admin("a1"), s, "instructor", NOW) for s in students])
        assert outcomes == ["ok"] * 10
        with db.transaction() as tx:
            assert len(recent_audit(tx, limit=100)) == 10
        assert all(roles(db)[s][0] == "instructor" for s in students)


def test_without_the_administrators_lock_postgresql_really_loses_the_last_admin():
    """Why the lock exists. On PostgreSQL (READ COMMITTED) two transactions that both count '2 admins' both succeed;
    SQLite's own locking hides the problem, so this only means something on PostgreSQL."""
    import time

    class Unlocked(SqlUserStore):
        @__import__("contextlib").contextmanager
        def transaction(self):
            with self.database.transaction() as tx:                    # no lock_key
                token = self._current.set(tx)
                try:
                    yield
                finally:
                    self._current.reset(token)

        def count_active_admins(self):
            count = super().count_active_admins()
            time.sleep(0.02)                                          # widen the window between the count and the write
            return count

    with database("postgresql") as db:
        service = RoleService(Unlocked(db, clock=lambda: NOW), SETTINGS)
        zero_rounds = 0
        for _ in range(30):
            seed(db, "a1", "a2", students=()) if not roles(db) else None
            with db.transaction() as tx:
                tx.execute("UPDATE users SET role = 'admin', suspended = :s", {"s": False})
            run_in_parallel([lambda: service.change_role(admin("a1"), "a2", "student", NOW),
                             lambda: service.change_role(admin("a2"), "a1", "student", NOW)])
            zero_rounds += not active_admins(db)
        assert zero_rounds > 0
