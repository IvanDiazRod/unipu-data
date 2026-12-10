"""Who may sign in and what happens the first time (FR-1.3, FR-1.4, FR-3.2, FR-29). SQLite and PostgreSQL."""
import threading
from datetime import timedelta

import pytest
from dbsupport import BACKENDS, NOW, add_user, database

from app.accounts import GB, MB, RoleSettings, parse_admin_emails
from app.auth.oidc import GoogleIdentity
from app.auth.sessions import Sessions
from app.auth.signin import AccountConflict, AccountDisabled, DomainNotAllowed, domain_allowed, sign_in
from app.db.users import Users
from app.permissions import AccountType, Role

DOMAINS = frozenset({"unipu.hr"})
USERS = Users(RoleSettings(admin_emails=parse_admin_emails("boss@unipu.hr")))
DAY = timedelta(days=1)


def identity(email="ana.horvat@unipu.hr", sub="g-ana", hd="unipu.hr", name="Ana Horvat"):
    return GoogleIdentity(sub=sub, email=email, email_verified=True, hd=hd, name=name, picture=None)


def go(db, who, domains=DOMAINS, now=NOW, users=USERS):
    with db.transaction(write=True) as tx:
        return sign_in(tx, users, who, domains, now)


# ---------------------------------------------------------------- the domain rule
@pytest.mark.parametrize("hd, email, expected", [
    ("unipu.hr", "ana@unipu.hr", True),
    (None, "ana@unipu.hr", False),                          # no hd: a personal Google account
    (None, "someone@gmail.com", False),
    ("example.org", "ana@example.org", False),              # another Workspace domain
    ("unipu.hr", "ana@example.org", False),                 # hd says unipu.hr but the address is not: both must agree
    ("example.org", "ana@unipu.hr", False),
    ("sub.unipu.hr", "ana@sub.unipu.hr", False),            # exact match, no subdomains
    ("unipu.hr", "ana@unipu.hr.evil.com", False),
    ("unipu.hr", "ana@evilunipu.hr", False),
])
def test_domain_allowed(hd, email, expected):
    assert domain_allowed(identity(email=email, hd=hd), DOMAINS) is expected


def test_several_allowed_domains():
    both = frozenset({"unipu.hr", "example.org"})
    assert domain_allowed(identity(email="x@example.org", hd="example.org"), both)
    assert domain_allowed(identity(email="x@unipu.hr", hd="unipu.hr"), both)
    # each of the two must be allowed; they do not have to be the same domain (a Workspace account can have an alias address)
    assert domain_allowed(identity(email="x@example.org", hd="unipu.hr"), both)
    assert not domain_allowed(identity(email="x@other.org", hd="unipu.hr"), both)
    assert not domain_allowed(identity(email="x@unipu.hr", hd="other.org"), both)


# ---------------------------------------------------------------- the first sign-in (FR-1.4)
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_first_sign_in_creates_a_student(backend):
    with database(backend) as db:
        result = go(db, identity())
    user = result.user
    assert result.created and not result.linked
    assert user.email == "ana.horvat@unipu.hr" and user.handle == "ana-horvat" and user.display_name == "Ana Horvat"
    assert user.role == Role.STUDENT and user.quota_bytes == 500 * MB and user.google_sub == "g-ana"
    assert user.account_type == AccountType.DOMAIN and not user.suspended and user.last_seen_at == NOW


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_email_in_admin_emails_becomes_an_admin_at_the_first_sign_in_only(backend):
    with database(backend) as db:
        boss = go(db, identity(email="boss@unipu.hr", sub="g-boss", name="Boss")).user
        assert boss.role == Role.ADMIN and boss.quota_bytes == 2 * GB                 # FR-3.2
        with db.transaction() as tx:
            tx.execute("UPDATE users SET role = 'student' WHERE id = :id", {"id": boss.id})
        again = go(db, identity(email="boss@unipu.hr", sub="g-boss", name="Boss")).user
        assert again.role == Role.STUDENT                                             # a later decision is not undone at sign-in


@pytest.mark.parametrize("backend", BACKENDS)
def test_signing_in_again_finds_the_same_account(backend):
    with database(backend) as db:
        first = go(db, identity())
        second = go(db, identity(name="Ana H."), now=NOW + DAY)
        assert second.user.id == first.user.id and not second.created and not second.linked
        assert second.user.last_seen_at == NOW + DAY and second.user.display_name == "Ana Horvat"     # a name already set is kept
        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM users") == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_account_follows_the_google_identity_not_the_address(backend):
    with database(backend) as db:
        first = go(db, identity()).user
        renamed = go(db, identity(email="ana.h@unipu.hr"), now=NOW + DAY)              # the university renamed the address
        assert renamed.user.id == first.id and renamed.user.email == "ana.horvat@unipu.hr"


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_missing_display_name_is_filled_in(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            USERS.create(tx, email="ana.horvat@unipu.hr", now=NOW, google_sub="g-ana")
        assert go(db, identity()).user.display_name == "Ana Horvat"


# ---------------------------------------------------------------- refusing the wrong accounts (FR-1.3)
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("who", [
    identity(email="someone@gmail.com", hd=None, sub="g-1"), identity(email="x@example.org", hd="example.org", sub="g-2"),
    identity(email="x@example.org", hd="unipu.hr", sub="g-3"), identity(email="x@unipu.hr", hd=None, sub="g-4"),
])
def test_accounts_outside_the_domain_are_refused_and_nothing_is_created(backend, who):
    with database(backend) as db:
        with pytest.raises(DomainNotAllowed) as error:
            go(db, who)
        assert error.value.status_code == 403
        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM users") == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_existing_account_must_still_belong_to_the_domain_on_every_sign_in(backend):
    with database(backend) as db:
        go(db, identity())
        with pytest.raises(DomainNotAllowed):
            go(db, identity(hd=None), now=NOW + DAY)                                   # e.g. the Workspace account was removed
        with pytest.raises(DomainNotAllowed):
            go(db, identity(), domains=frozenset({"example.org"}), now=NOW + DAY)        # the domain list was changed


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_suspended_account_cannot_sign_in(backend):
    with database(backend) as db:
        user = go(db, identity()).user
        with db.transaction() as tx:
            tx.execute("UPDATE users SET suspended = :s WHERE id = :id", {"s": True, "id": user.id})
        with pytest.raises(AccountDisabled) as error:
            go(db, identity(), now=NOW + DAY)
        assert error.value.status_code == 403
        with db.transaction() as tx:
            assert tx.scalar("SELECT last_seen_at FROM users WHERE id = :id", {"id": user.id}) is not None
            assert Sessions().count(tx, user.id) == 0


# ---------------------------------------------------------------- temporary accounts (FR-1.3 exception, FR-29)
def guest(tx, expires, **columns):
    add_user(tx, "guest", email="lecturer@gmail.com", handle="lecturer", account_type="temporary", expires_at=expires, quota_bytes=0, **columns)


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_active_temporary_account_may_sign_in_with_any_google_account(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            guest(tx, NOW + 30 * DAY)
        first = go(db, identity(email="lecturer@gmail.com", hd=None, sub="g-guest", name="Guest Lecturer"))
        assert first.user.id == "guest" and first.linked and not first.created
        assert first.user.role == Role.STUDENT and first.user.account_type == AccountType.TEMPORARY and first.user.google_sub == "g-guest"
        second = go(db, identity(email="lecturer@gmail.com", hd=None, sub="g-guest"), now=NOW + DAY)
        assert second.user.id == "guest" and not second.linked                          # afterwards it is found by Google identity


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_temporary_account_expires_exactly_at_its_expiry_and_stays_refused(backend):
    expiry = NOW + 10 * DAY
    with database(backend) as db:
        with db.transaction() as tx:
            guest(tx, expiry)
        who = identity(email="lecturer@gmail.com", hd=None, sub="g-guest")
        assert go(db, who, now=expiry - timedelta(seconds=1)).user.id == "guest"
        with pytest.raises(AccountDisabled):
            go(db, who, now=expiry)
        with pytest.raises(AccountDisabled):
            go(db, who, now=expiry + 5 * DAY)


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_suspended_temporary_account_is_refused(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            guest(tx, NOW + 30 * DAY, suspended=True)
        with pytest.raises(AccountDisabled):
            go(db, identity(email="lecturer@gmail.com", hd=None, sub="g-guest"))


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_stranger_cannot_become_a_guest_by_signing_in(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            guest(tx, NOW + 30 * DAY)
        with pytest.raises(DomainNotAllowed):
            go(db, identity(email="stranger@gmail.com", hd=None, sub="g-stranger"))
        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM users") == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_account_linked_to_one_google_identity_refuses_another_with_the_same_email(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            guest(tx, NOW + 30 * DAY, google_sub="g-the-real-guest")
        with pytest.raises(AccountConflict) as error:
            go(db, identity(email="lecturer@gmail.com", hd=None, sub="g-someone-else"))
        assert error.value.status_code == 409
        go(db, identity(email="ana.horvat@unipu.hr", sub="g-ana"))
        with pytest.raises(AccountConflict):
            go(db, identity(email="ana.horvat@unipu.hr", sub="g-another-ana"), now=NOW + DAY)


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_guest_cannot_use_the_exception_to_skip_the_expiry_by_changing_the_domain_list(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            guest(tx, NOW - DAY)
        with pytest.raises(AccountDisabled):
            go(db, identity(email="lecturer@gmail.com", hd=None, sub="g"), domains=frozenset({"gmail.com"}))


# ---------------------------------------------------------------- races
@pytest.mark.parametrize("backend", BACKENDS)
def test_losing_a_race_to_create_the_account_finds_the_other_one(backend):
    class Blind(Users):
        once = True

        def by_google_sub(self, tx, sub):
            if Blind.once:
                Blind.once = False
                return None                                      # looks like nobody exists yet
            return super().by_google_sub(tx, sub)

        def by_email(self, tx, email):
            return None if not Blind.once and False else super().by_email(tx, email)

    with database(backend) as db:
        go(db, identity())                                          # somebody else created it first
        result = go(db, identity(), users=Blind(USERS.role_settings), now=NOW + DAY)
        assert not result.created and result.user.google_sub == "g-ana"
        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM users") == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_eight_first_sign_ins_at_once_create_one_account(backend):
    with database(backend) as db:
        barrier, outcomes = threading.Barrier(8), []

        def sign():
            barrier.wait()
            try:
                outcomes.append(go(db, identity()).user.id)
            except Exception as error:                         # noqa: BLE001
                outcomes.append(repr(error))

        threads = [threading.Thread(target=sign) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(set(outcomes)) == 1 and not outcomes[0].startswith(("Account", "Integrity", "Domain")), outcomes
        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM users") == 1


# ---------------------------------------------------------------- sign-in and session together
@pytest.mark.parametrize("backend", BACKENDS)
def test_sign_in_and_session_creation_are_one_transaction(backend):
    sessions = Sessions()
    with database(backend) as db:
        with pytest.raises(RuntimeError):
            with db.transaction() as tx:
                user = sign_in(tx, USERS, identity(), DOMAINS, NOW).user
                sessions.create(tx, user.id, NOW)
                raise RuntimeError("something failed after signing in")
        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM users") == 0 and tx.scalar("SELECT count(*) FROM sessions") == 0
        with db.transaction() as tx:
            user = sign_in(tx, USERS, identity(), DOMAINS, NOW).user
            token = sessions.create(tx, user.id, NOW)
        with db.transaction() as tx:
            assert sessions.authenticate(tx, token, NOW).user.email == "ana.horvat@unipu.hr"
