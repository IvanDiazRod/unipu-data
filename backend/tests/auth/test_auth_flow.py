"""The whole sign-in flow without a web framework: login, callback, sessions, cookies, /me and sign-out. SQLite and PostgreSQL."""

import io
import logging
import urllib.parse
from datetime import timedelta

import pytest

from authsupport import ENV, NOW, OTHER, PRODUCTION, FakeGoogle
from dbsupport import BACKENDS, add_user, database

from app.accounts import GB, MB
from app.auth.cookies import clear_cookie
from app.auth.oidc import NotConfigured
from app.auth.service import AuthService, CsrfFailed, public_user
from app.auth.sessions import hash_token
from app.core.logging import configure_logging
from app.core.settings import Settings
from app.permissions import AccountType, Role, Unauthenticated


DAY = timedelta(days=1)

SITE = "http://localhost:8080"
FRONTEND_SITE = ENV["FRONTEND_BASE_URL"]


# ======================================================================================
# Test helpers
# ======================================================================================

def build(db, env=None):
    settings = Settings.from_env(env or ENV)
    google = FakeGoogle(settings)

    return AuthService(
        settings,
        db,
        google.oidc,
    ), google, settings


def cookie_jar(result):
    """What the browser would now hold: name to value, with cleared cookies removed."""
    return {
        cookie.name: cookie.value
        for cookie in result.cookies
        if cookie.value
    }


def sign_in(
    service,
    google,
    claims=None,
    key=None,
    cookies=None,
    next_path="/datasets",
    now=NOW,
    callback_now=None,
    state=None,
):
    """Play the whole round trip. Returns (login result, callback result)."""
    login = service.login(next_path, now)

    query = dict(
        urllib.parse.parse_qsl(
            urllib.parse.urlsplit(login.location).query
        )
    )

    jar = {
        login.cookies[0].name: login.cookies[0].value,
        **(cookies or {}),
    }

    google.cookie = login.cookies[0].value
    google.now = callback_now or now
    google.claims = claims or {}

    if key is not None:
        google.key = key

    return (
        login,
        service.callback(
            {
                "code": "auth-code",
                "state": state or query["state"],
            },
            jar,
            callback_now or now,
        ),
    )


def user_count(db):
    with db.transaction() as tx:
        return tx.scalar("SELECT count(*) FROM users")


# ======================================================================================
# Browser: start Google sign-in
# ======================================================================================

@pytest.mark.parametrize("backend", BACKENDS)
def test_login_redirects_to_google_and_sets_the_attempt_cookie(backend):
    with database(backend) as db:
        service, _, _ = build(db)
        login = service.login("/datasets", NOW)

    query = dict(
        urllib.parse.parse_qsl(
            urllib.parse.urlsplit(login.location).query
        )
    )

    assert login.status == 302
    assert login.location.startswith(
        "https://accounts.google.com/o/oauth2/v2/auth?"
    )

    assert query["hd"] == "unipu.hr"
    assert query["code_challenge_method"] == "S256"
    assert query["response_type"] == "code"

    [cookie] = login.cookies

    assert cookie.name == "unipu_oauth"
    assert cookie.http_only
    assert cookie.same_site == "Lax"
    assert cookie.max_age == 600


@pytest.mark.parametrize("backend", BACKENDS)
def test_login_without_google_credentials_says_so(backend):
    with database(backend) as db:
        service, _, _ = build(
            db,
            {
                **ENV,
                "GOOGLE_CLIENT_ID": "",
                "GOOGLE_CLIENT_SECRET": "",
            },
        )

        with pytest.raises(NotConfigured) as error:
            service.login("/", NOW)

        assert error.value.status_code == 503


# ======================================================================================
# Successful sign-in
# ======================================================================================

@pytest.mark.parametrize("backend", BACKENDS)
def test_a_good_sign_in_creates_the_user_a_session_and_redirects_back(backend):
    with database(backend) as db:
        service, google, settings = build(db)

        _, result = sign_in(service, google)

        assert result.status == 303
        assert result.location == (
            f"{settings.frontend_base_url}/datasets"
        )

        session, attempt = result.cookies

        assert session.name == "unipu_session"
        assert session.http_only
        assert session.same_site == "Lax"
        assert session.max_age == 14 * 86400

        assert attempt.name == "unipu_oauth"
        assert attempt.value == ""
        assert attempt.max_age == 0

        found = service.authenticate(
            {session.name: session.value},
            NOW + timedelta(minutes=1),
        )

        assert found.user.email == "ana.horvat@unipu.hr"
        assert found.user.role == Role.STUDENT
        assert found.user.quota_bytes == 500 * MB

        assert found.actor.user_id == found.user.id
        assert found.actor.role == Role.STUDENT

        with db.transaction() as tx:
            assert tx.scalar("SELECT id FROM sessions") == hash_token(
                session.value
            )


@pytest.mark.parametrize("backend", BACKENDS)
def test_in_production_the_cookie_is_secure_and_host_prefixed(backend):
    with database(backend) as db:
        service, google, settings = build(db, PRODUCTION)

        login, result = sign_in(service, google)

        session = result.cookies[0]

        assert result.location == (
            f"{settings.frontend_base_url}/datasets"
        )

        assert session.name == "__Host-unipu_session"
        assert session.secure

        assert session.header() == (
            f"__Host-unipu_session={session.value}; "
            "Path=/; Max-Age=1209600; "
            "Secure; HttpOnly; SameSite=Lax"
        )

        assert login.cookies[0].name == "__Host-unipu_oauth"
        assert login.cookies[0].secure

        assert service.authenticate(
            {session.name: session.value},
            NOW,
        ) is not None


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_email_in_admin_emails_is_an_admin_from_the_first_sign_in(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        _, result = sign_in(
            service,
            google,
            {
                "sub": "g-boss",
                "email": "boss@unipu.hr",
                "name": "The Boss",
            },
        )

        found = service.authenticate(
            cookie_jar(result),
            NOW,
        )

        assert found.user.role == Role.ADMIN
        assert found.user.quota_bytes == 2 * GB


# ======================================================================================
# Safe return destinations
# ======================================================================================

@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "next_path, expected",
    [
        ("/datasets/7?tab=data", "/datasets/7?tab=data"),
        (None, "/"),
        ("//evil.com", "/"),
        ("https://evil.com", "/"),
        ("/\t/evil.com", "/"),
    ],
)
def test_the_person_is_only_ever_sent_to_a_page_on_this_site(
    backend,
    next_path,
    expected,
):
    with database(backend) as db:
        service, google, settings = build(db)

        _, result = sign_in(
            service,
            google,
            next_path=next_path,
        )

        assert result.location == (
            f"{settings.frontend_base_url}{expected}"
        )


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_new_sign_in_replaces_any_session_the_browser_already_had(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        _, first = sign_in(service, google)
        old = cookie_jar(first)

        _, second = sign_in(
            service,
            google,
            cookies=old,
            now=NOW + DAY,
        )

        new = cookie_jar(second)

        assert new["unipu_session"] != old["unipu_session"]

        assert service.authenticate(
            old,
            NOW + DAY,
        ) is None

        assert service.authenticate(
            new,
            NOW + DAY,
        ) is not None


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_guest_lecturer_signs_in_with_a_personal_google_account(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            add_user(
                tx,
                "guest",
                email="lecturer@gmail.com",
                handle="lecturer",
                account_type="temporary",
                expires_at=NOW + 30 * DAY,
                quota_bytes=0,
            )

        service, google, _ = build(db)

        _, result = sign_in(
            service,
            google,
            {
                "sub": "g-guest",
                "email": "lecturer@gmail.com",
                "hd": None,
            },
        )

        found = service.authenticate(
            cookie_jar(result),
            NOW,
        )

        assert found.user.id == "guest"
        assert found.user.account_type == AccountType.TEMPORARY
        assert found.actor.expires_at == NOW + 30 * DAY


# ======================================================================================
# Refused sign-ins: errors return to the frontend
# ======================================================================================

def refused(result, code):
    """Assert that a refused sign-in returns to the frontend and clears the OAuth attempt."""
    expected_location = (
        f"{FRONTEND_SITE}/login?error={code}"
    )

    assert result.status == 302
    assert result.location == expected_location

    assert not any(cookie.value for cookie in result.cookies), (
        "a refused sign-in must not set any cookie with a value"
    )

    assert [cookie.name for cookie in result.cookies] == [
        "unipu_oauth"
    ]

    assert result.cookies[0].max_age == 0


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "claims, code",
    [
        (
            {
                "hd": None,
                "email": "someone@gmail.com",
                "sub": "g-1",
            },
            "domain_not_allowed",
        ),
        (
            {
                "hd": "example.org",
                "email": "x@example.org",
                "sub": "g-2",
            },
            "domain_not_allowed",
        ),
        (
            {"email_verified": False},
            "email_not_verified",
        ),
        (
            {"nonce": "somebody-elses-nonce"},
            "invalid_id_token",
        ),
        (
            {"aud": "another-client"},
            "invalid_id_token",
        ),
        (
            {"exp": 1},
            "invalid_id_token",
        ),
    ],
)
def test_refused_identities_create_nothing(backend, claims, code):
    with database(backend) as db:
        service, google, _ = build(db)

        _, result = sign_in(
            service,
            google,
            claims,
        )

        refused(result, code)

        assert user_count(db) == 0

        with db.transaction() as tx:
            assert tx.scalar("SELECT count(*) FROM sessions") == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_token_signed_with_the_wrong_key_is_refused(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        _, result = sign_in(
            service,
            google,
            key=OTHER,
        )

        refused(result, "invalid_id_token")
        assert user_count(db) == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_callback_with_a_state_the_browser_never_started_is_refused(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        _, result = sign_in(
            service,
            google,
            state="state-forged-by-an-attacker",
        )

        refused(result, "invalid_state")

        assert google.requests == []
        assert user_count(db) == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_callback_without_the_attempt_cookie_is_refused(backend):
    with database(backend) as db:
        service, _, _ = build(db)

        service.login("/", NOW)

        result = service.callback(
            {
                "code": "c",
                "state": "s",
            },
            {},
            NOW,
        )

        refused(result, "invalid_state")


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_sign_in_that_takes_more_than_ten_minutes_is_refused(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        _, result = sign_in(
            service,
            google,
            callback_now=NOW + timedelta(minutes=10),
        )

        refused(result, "invalid_state")


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_person_cancelling_at_google_goes_back_to_the_login_page(backend):
    with database(backend) as db:
        service, _, _ = build(db)

        result = service.callback(
            {"error": "access_denied"},
            {},
            NOW,
        )

        refused(result, "access_denied")


@pytest.mark.parametrize("backend", BACKENDS)
def test_suspended_and_conflicting_accounts_are_refused(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        _, ok = sign_in(service, google)

        user = service.authenticate(
            cookie_jar(ok),
            NOW,
        ).user

        with db.transaction() as tx:
            tx.execute(
                "UPDATE users SET suspended = :s WHERE id = :id",
                {
                    "s": True,
                    "id": user.id,
                },
            )

        _, again = sign_in(
            service,
            google,
            now=NOW + DAY,
        )

        refused(again, "account_disabled")

        # Same address, but another Google identity.
        _, other = sign_in(
            service,
            google,
            {"sub": "g-another-ana"},
            now=NOW + DAY,
        )

        refused(other, "account_conflict")


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_expired_guest_is_refused_at_the_exact_expiry(backend):
    expiry = NOW + 10 * DAY

    with database(backend) as db:
        with db.transaction() as tx:
            add_user(
                tx,
                "guest",
                email="lecturer@gmail.com",
                handle="lecturer",
                account_type="temporary",
                expires_at=expiry,
                quota_bytes=0,
            )

        service, google, _ = build(db)

        claims = {
            "sub": "g-guest",
            "email": "lecturer@gmail.com",
            "hd": None,
        }

        _, result = sign_in(
            service,
            google,
            claims,
            now=expiry,
        )

        refused(result, "account_disabled")


# ======================================================================================
# Session authentication
# ======================================================================================

@pytest.mark.parametrize("backend", BACKENDS)
def test_requests_without_a_valid_cookie_are_not_signed_in(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        sign_in(service, google)

        invalid_jars = (
            {},
            {"unipu_session": ""},
            {"unipu_session": "garbage"},
            {"other_cookie": "x"},
            {"__Host-unipu_session": "x"},
        )

        for jar in invalid_jars:
            assert service.authenticate(jar, NOW) is None

        with pytest.raises(Unauthenticated) as error:
            service.me({}, NOW)

        assert error.value.status_code == 401


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_cookie_is_renewed_when_the_sliding_window_moves(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        _, result = sign_in(service, google)
        jar = cookie_jar(result)

        quick = service.authenticate(
            jar,
            NOW + timedelta(minutes=2),
        )

        assert quick.cookies == ()

        later = service.authenticate(
            jar,
            NOW + timedelta(hours=1),
        )

        [renewed] = later.cookies

        assert renewed.name == "unipu_session"
        assert renewed.value == jar["unipu_session"]
        assert renewed.max_age == 14 * 86400


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_session_idle_for_14_days_is_over(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        jar = cookie_jar(
            sign_in(service, google)[1]
        )

        assert service.authenticate(
            jar,
            NOW + 14 * DAY - timedelta(seconds=1),
        ) is not None

        jar2 = cookie_jar(
            sign_in(
                service,
                google,
                now=NOW + 30 * DAY,
            )[1]
        )

        assert service.authenticate(
            jar,
            NOW + 30 * DAY,
        ) is None

        assert service.authenticate(
            jar2,
            NOW + 30 * DAY,
        ) is not None


@pytest.mark.parametrize("backend", BACKENDS)
def test_what_the_browser_is_told_about_the_user_contains_nothing_internal(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        found = service.me(
            cookie_jar(sign_in(service, google)[1]),
            NOW,
        )

        shown = public_user(found.user)

    assert set(shown) == {
        "id",
        "email",
        "handle",
        "display_name",
        "role",
        "account_type",
        "quota_bytes",
        "used_bytes",
        "expires_at",
    }

    assert shown["email"] == "ana.horvat@unipu.hr"
    assert shown["role"] == "student"
    assert shown["expires_at"] is None
    assert "g-ana" not in str(shown)


# ======================================================================================
# Sign out (FR-1.6)
# ======================================================================================

@pytest.mark.parametrize("backend", BACKENDS)
def test_signing_out_invalidates_the_session_on_the_server(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        jar = cookie_jar(
            sign_in(service, google)[1]
        )

        # The real browser sends requests from the frontend origin.
        result = service.logout(
            jar,
            FRONTEND_SITE,
            None,
        )

        assert result.status == 204
        assert result.cookies == (
            clear_cookie("unipu_session", False),
        )

        # Even if someone kept the old cookie, the session is revoked.
        assert service.authenticate(jar, NOW) is None

        assert service.logout(
            jar,
            FRONTEND_SITE,
            None,
        ).status == 204

        assert service.logout(
            {},
            FRONTEND_SITE,
            None,
        ).status == 204


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "origin, referer",
    [
        ("https://evil.example", None),
        (None, None),
        ("null", None),
        (None, "https://evil.example/x"),
    ],
)
def test_a_sign_out_from_another_site_is_refused_and_changes_nothing(
    backend,
    origin,
    referer,
):
    with database(backend) as db:
        service, google, _ = build(db)

        jar = cookie_jar(
            sign_in(service, google)[1]
        )

        with pytest.raises(CsrfFailed) as error:
            service.logout(
                jar,
                origin,
                referer,
            )

        assert error.value.status_code == 403
        assert error.value.code == "csrf_failed"

        assert service.authenticate(jar, NOW) is not None


@pytest.mark.parametrize("backend", BACKENDS)
def test_sign_out_accepts_the_frontend_referer_when_there_is_no_origin(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        jar = cookie_jar(
            sign_in(service, google)[1]
        )

        result = service.logout(
            jar,
            None,
            FRONTEND_SITE + "/datasets",
        )

        assert result.status == 204


@pytest.mark.parametrize("backend", BACKENDS)
def test_sign_out_still_accepts_the_backend_origin(backend):
    with database(backend) as db:
        service, google, _ = build(db)

        jar = cookie_jar(
            sign_in(service, google)[1]
        )

        result = service.logout(
            jar,
            SITE,
            None,
        )

        assert result.status == 204


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_csrf_check_can_be_used_by_any_endpoint_that_changes_data(backend):
    with database(backend) as db:
        service, _, _ = build(db)

        service.check_csrf("GET", None, None)

        # Both configured origins must be accepted.
        service.check_csrf("DELETE", SITE, None)
        service.check_csrf("DELETE", FRONTEND_SITE, None)

        # Other origins must still be rejected.
        with pytest.raises(CsrfFailed):
            service.check_csrf(
                "DELETE",
                "https://evil.example",
                None,
            )


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_dead_session_cookie_helper_matches_the_session_cookie(backend):
    with database(backend) as db:
        dev, _, _ = build(db)
        prod, _, _ = build(db, PRODUCTION)

        assert dev.dead_session_cookie().header() == (
            "unipu_session=; Path=/; Max-Age=0; "
            "HttpOnly; SameSite=Lax"
        )

        assert prod.dead_session_cookie().header() == (
            "__Host-unipu_session=; Path=/; Max-Age=0; "
            "Secure; HttpOnly; SameSite=Lax"
        )


# ======================================================================================
# Sensitive information must never appear in logs
# ======================================================================================

@pytest.mark.parametrize("backend", BACKENDS)
def test_logs_never_contain_tokens_codes_cookies_or_email_addresses(backend):
    stream = io.StringIO()

    configure_logging(
        "DEBUG",
        True,
        stream,
    )

    try:
        with database(backend) as db:
            service, google, _ = build(db)

            _, ok = sign_in(service, google)

            token = cookie_jar(ok)["unipu_session"]

            # Refused identity.
            sign_in(
                service,
                google,
                {
                    "hd": None,
                    "email": "private.person@gmail.com",
                    "sub": "g-private",
                },
            )

            # Invalid callback.
            service.callback(
                {
                    "code": "very-secret-code",
                    "state": "s",
                },
                {
                    "unipu_oauth": "cookie-value",
                },
                NOW,
            )

    finally:
        for handler in list(logging.getLogger().handlers):
            if getattr(handler, "_unipu_handler", False):
                logging.getLogger().removeHandler(handler)

    text = stream.getvalue()

    for secret in (
        token,
        "very-secret-code",
        "cookie-value",
        "google-client-secret",
        "private.person",
        "ana.horvat",
        "g-private",
    ):
        assert secret not in text, secret

    assert "signed in" in text
    assert "sign-in refused" in text