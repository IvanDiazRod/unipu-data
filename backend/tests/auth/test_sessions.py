"""Server-side sessions: hashed tokens, sliding 14-day idle expiry, revocation. SQLite and PostgreSQL."""
from datetime import timedelta

import pytest
from dbsupport import BACKENDS, NOW, add_user, database

from app.auth.sessions import MAX_TOKEN_LENGTH, REFRESH_AFTER, Sessions, hash_token, new_token
from app.db.users import Users
from app.permissions import AccountType, Role

U, S = Users(), Sessions()
DAY = timedelta(days=1)


def user(tx, user_id="u1", **columns):
    add_user(tx, user_id, **columns)
    return user_id


# ---------------------------------------------------------------- tokens
def test_tokens_are_long_random_and_never_repeat():
    tokens = {new_token() for _ in range(2000)}
    assert len(tokens) == 2000 and all(len(t) >= 43 for t in tokens)               # 256 bits


def test_the_hash_is_sha256_hex_and_differs_from_the_token():
    token = new_token()
    assert len(hash_token(token)) == 64 and hash_token(token) != token and hash_token(token) == hash_token(token)
    assert hash_token("a") != hash_token("b")


@pytest.mark.parametrize("backend", BACKENDS)
def test_only_the_hash_of_the_token_is_stored(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        stored = [r["id"] for r in tx.all("SELECT id FROM sessions")]
        everything = str(tx.all("SELECT * FROM sessions"))
    assert stored == [hash_token(token)] and token not in everything


# ---------------------------------------------------------------- using a session
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_session_gives_back_its_user(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx, email="ana@unipu.hr"), NOW)
        info = S.authenticate(tx, token, NOW + timedelta(seconds=30))
    assert info.user.id == "u1" and info.user.email == "ana@unipu.hr" and info.created_at == NOW
    assert info.refreshed is False and info.last_seen_at == NOW                 # used again within a few minutes: no write


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("token", [None, "", "not-a-token", "x" * 43, "x" * (MAX_TOKEN_LENGTH + 1), " ", "../../etc/passwd", "a' OR '1'='1"])
def test_anything_that_is_not_a_live_token_is_refused(backend, token):
    with database(backend) as db, db.transaction() as tx:
        S.create(tx, user(tx), NOW)
        assert S.authenticate(tx, token, NOW) is None


@pytest.mark.parametrize("backend", BACKENDS)
def test_another_users_session_cannot_be_used_by_changing_the_hash(backend):
    with database(backend) as db, db.transaction() as tx:
        first = S.create(tx, user(tx, "u1"), NOW)
        second = S.create(tx, user(tx, "u2"), NOW)
        assert S.authenticate(tx, first, NOW).user.id == "u1" and S.authenticate(tx, second, NOW).user.id == "u2"
        assert S.authenticate(tx, first[:-1] + ("A" if first[-1] != "A" else "B"), NOW) is None


# ---------------------------------------------------------------- the 14-day idle window (FR-1.5)
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_session_idle_for_14_days_expires_and_is_deleted(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        assert S.authenticate(tx, token, NOW + 14 * DAY - timedelta(seconds=1)) is not None
        # a fresh session for the boundary: exactly 14 days idle is expired
        other = S.create(tx, user(tx, "u2"), NOW)
        assert S.authenticate(tx, other, NOW + 14 * DAY) is None
        assert tx.scalar("SELECT count(*) FROM sessions WHERE id = :id", {"id": hash_token(other)}) == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_use_slides_the_window_so_an_active_session_outlives_14_days(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        moment = NOW
        for _ in range(6):                                                         # a visit every 10 days for 60 days
            moment += 10 * DAY
            info = S.authenticate(tx, token, moment)
            assert info is not None and info.refreshed is True and info.last_seen_at == moment
        assert S.authenticate(tx, token, moment + 14 * DAY) is None                  # then 14 idle days end it


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_timestamp_is_written_at_most_every_few_minutes(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        assert S.authenticate(tx, token, NOW + REFRESH_AFTER - timedelta(seconds=1)).refreshed is False
        assert S.authenticate(tx, token, NOW + REFRESH_AFTER).refreshed is True
        stored = tx.scalar("SELECT last_seen_at FROM sessions")
    from app.db.connection import to_datetime
    assert to_datetime(stored) == NOW + REFRESH_AFTER


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_clock_that_goes_backwards_does_not_expire_anything(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        assert S.authenticate(tx, token, NOW - 30 * DAY) is not None


def test_the_idle_window_is_configurable_and_validated():
    assert Sessions(idle_days=3).idle == 3 * DAY
    with pytest.raises(ValueError):
        Sessions(idle_days=0)


# ---------------------------------------------------------------- the user behind the session is checked every time
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_suspended_user_loses_the_session_at_once(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        assert S.authenticate(tx, token, NOW) is not None
        tx.execute("UPDATE users SET suspended = :s WHERE id = 'u1'", {"s": True})
        assert S.authenticate(tx, token, NOW) is None and S.count(tx, "u1") == 0
        tx.execute("UPDATE users SET suspended = :s WHERE id = 'u1'", {"s": False})
        assert S.authenticate(tx, token, NOW) is None                                # deleted: it does not come back


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_guest_session_ends_when_the_account_expires(backend):
    expiry = NOW + 30 * DAY
    with database(backend) as db, db.transaction() as tx:
        guest = user(tx, "guest", account_type="temporary", expires_at=expiry, quota_bytes=0)
        token = S.create(tx, guest, expiry - 2 * DAY)                                  # recent, so idleness is not the reason
        assert S.authenticate(tx, token, expiry - timedelta(seconds=1)) is not None
        assert S.authenticate(tx, token, expiry) is None and S.count(tx, guest) == 0          # FR-29.4, at the exact moment


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_role_change_is_seen_on_the_next_request(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        assert S.authenticate(tx, token, NOW).user.role == Role.STUDENT
        tx.execute("UPDATE users SET role = 'instructor' WHERE id = 'u1'")
        assert S.authenticate(tx, token, NOW).user.role == Role.INSTRUCTOR


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_user_converts_to_the_actor_the_permission_rules_use(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx, "g", account_type="temporary", expires_at=NOW + 5 * DAY, quota_bytes=0, restricted_to_shared=True), NOW)
        actor = S.authenticate(tx, token, NOW).user.to_actor()
    assert actor.account_type == AccountType.TEMPORARY and actor.restricted_to_shared and actor.expires_at == NOW + 5 * DAY


# ---------------------------------------------------------------- signing out and cleaning up
@pytest.mark.parametrize("backend", BACKENDS)
def test_signing_out_invalidates_the_session_on_the_server(backend):
    with database(backend) as db, db.transaction() as tx:
        token = S.create(tx, user(tx), NOW)
        assert S.revoke(tx, token) is True
        assert S.authenticate(tx, token, NOW) is None                                # FR-1.6
        assert S.revoke(tx, token) is False and S.revoke(tx, None) is False and S.revoke(tx, "x" * 300) is False


@pytest.mark.parametrize("backend", BACKENDS)
def test_revoking_all_sessions_touches_only_that_user(backend):
    with database(backend) as db, db.transaction() as tx:
        user(tx, "u1")
        user(tx, "u2")
        mine = [S.create(tx, "u1", NOW) for _ in range(3)]
        theirs = S.create(tx, "u2", NOW)
        assert S.revoke_all(tx, "u1") == 3 and S.revoke_all(tx, "u1") == 0
        assert all(S.authenticate(tx, t, NOW) is None for t in mine) and S.authenticate(tx, theirs, NOW) is not None


@pytest.mark.parametrize("backend", BACKENDS)
def test_several_sessions_of_one_user_are_independent(backend):
    with database(backend) as db, db.transaction() as tx:
        user(tx)
        laptop, phone = S.create(tx, "u1", NOW), S.create(tx, "u1", NOW)
        assert laptop != phone and S.count(tx, "u1") == 2
        S.revoke(tx, laptop)
        assert S.authenticate(tx, phone, NOW) is not None and S.count(tx, "u1") == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_purging_removes_only_idle_sessions(backend):
    with database(backend) as db, db.transaction() as tx:
        user(tx)
        old = S.create(tx, "u1", NOW)
        recent = S.create(tx, "u1", NOW + 10 * DAY)
        assert S.purge_idle(tx, NOW + 14 * DAY) == 1
        assert S.authenticate(tx, recent, NOW + 14 * DAY) is not None and S.authenticate(tx, old, NOW + 14 * DAY) is None


@pytest.mark.parametrize("backend", BACKENDS)
def test_sessions_disappear_with_their_user(backend):
    with database(backend) as db, db.transaction() as tx:
        S.create(tx, user(tx), NOW)
        tx.execute("DELETE FROM users WHERE id = 'u1'")
        assert tx.scalar("SELECT count(*) FROM sessions") == 0
