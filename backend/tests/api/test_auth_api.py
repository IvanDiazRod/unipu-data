
"""The sign-in endpoints over HTTP, with a fake Google and a real (SQLite) database.

Skips itself when FastAPI is not installed and runs in CI.
"""

import io
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from authsupport import ENV, FakeGoogle  # noqa: E402
from dbsupport import database  # noqa: E402
from fastapi import Depends  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.deps import current_user, optional_actor  # noqa: E402
from app.auth.service import Authenticated  # noqa: E402
from app.core.settings import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.permissions import Actor  # noqa: E402


SITE = "http://localhost:8080"
FRONTEND_SITE = ENV["FRONTEND_BASE_URL"]


class Harness:
    def __init__(self, db, env=None):
        self.settings = Settings.from_env(env or ENV)
        self.google = FakeGoogle(self.settings)
        self.app = create_app(
            self.settings,
            {},
            log_stream=io.StringIO(),
            google=self.google.oidc,
            database=db,
        )
        self.client = TestClient(
            self.app,
            base_url=SITE,
            follow_redirects=False,
        )

    def sign_in(self, claims=None, next_path="/datasets"):
        login = self.client.get(
            "/api/v1/auth/google/login",
            params={"next": next_path},
        )
        assert login.status_code == 302

        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]

        self.google.cookie = self.client.cookies.get("unipu_oauth")
        self.google.now = datetime.now(UTC)
        self.google.claims = claims or {}

        return self.client.get(
            "/api/v1/auth/google/callback",
            params={"code": "auth-code", "state": state},
        )


def set_cookies(response):
    return {
        line.split("=", 1)[0]: line
        for line in response.headers.get_list("set-cookie")
    }


def test_login_sends_the_browser_to_google_with_a_protected_attempt_cookie():
    with database("sqlite") as db:
        response = Harness(db).client.get(
            "/api/v1/auth/google/login",
            params={"next": "/datasets"},
        )

    assert response.status_code == 302
    assert response.headers["location"].startswith(
        "https://accounts.google.com/o/oauth2/v2/auth?"
    )

    attempt = set_cookies(response)["unipu_oauth"].lower()

    assert "httponly" in attempt
    assert "samesite=lax" in attempt
    assert "max-age=600" in attempt
    assert "path=/" in attempt
    assert response.headers["cache-control"] == "no-store"


def test_a_complete_sign_in_me_and_sign_out():
    with database("sqlite") as db:
        h = Harness(db)

        callback = h.sign_in()

        assert callback.status_code == 303
        assert callback.headers["location"] == f"{FRONTEND_SITE}/datasets"

        session = set_cookies(callback)["unipu_session"].lower()

        assert "httponly" in session
        assert "samesite=lax" in session
        assert "max-age=1209600" in session
        assert "path=/" in session

        me = h.client.get("/api/v1/auth/me")

        assert me.status_code == 200
        assert me.json()["email"] == "ana.horvat@unipu.hr"
        assert me.json()["role"] == "student"
        assert "google" not in str(me.json()).lower()
        assert "g-ana" not in str(me.json())

        out = h.client.post(
            "/api/v1/auth/logout",
            headers={"Origin": FRONTEND_SITE},
        )

        assert out.status_code == 204
        assert out.content == b""

        assert h.client.get("/api/v1/auth/me").status_code == 401


def test_me_without_a_session_is_a_401_in_the_srs_error_format():
    with database("sqlite") as db:
        h = Harness(db)

        response = h.client.get("/api/v1/auth/me")

        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthenticated"

        h.client.cookies.set("unipu_session", "garbage")

        assert h.client.get("/api/v1/auth/me").status_code == 401


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {},
        {"Origin": "null"},
        {"Referer": "https://evil.example/x"},
    ],
)
def test_signing_out_from_another_site_is_refused(headers):
    with database("sqlite") as db:
        h = Harness(db)

        h.sign_in()

        response = h.client.post(
            "/api/v1/auth/logout",
            headers=headers,
        )

        assert response.status_code == 403
        assert response.json()["error"]["code"] == "csrf_failed"

        # The rejected request must not invalidate the current session.
        assert h.client.get("/api/v1/auth/me").status_code == 200


def test_a_forged_state_goes_back_to_the_login_page():
    with database("sqlite") as db:
        h = Harness(db)

        h.client.get("/api/v1/auth/google/login")

        response = h.client.get(
            "/api/v1/auth/google/callback",
            params={"code": "c", "state": "forged"},
        )

        assert response.status_code == 302
        assert response.headers["location"] == (
            f"{FRONTEND_SITE}/login?error=invalid_state"
        )
        assert h.client.get("/api/v1/auth/me").status_code == 401


def test_an_account_outside_the_domain_goes_back_to_the_login_page_and_gets_no_session():
    with database("sqlite") as db:
        h = Harness(db)

        response = h.sign_in(
            {
                "hd": None,
                "email": "someone@gmail.com",
                "sub": "g-1",
            }
        )

        assert response.headers["location"] == (
            f"{FRONTEND_SITE}/login?error=domain_not_allowed"
        )

        cookies = set_cookies(response)

        assert (
            "unipu_session" not in cookies
            or "max-age=0" in cookies["unipu_session"].lower()
        )

        assert h.client.get("/api/v1/auth/me").status_code == 401


def test_without_google_credentials_login_is_a_503_that_says_so():
    with database("sqlite") as db:
        h = Harness(
            db,
            {
                **ENV,
                "GOOGLE_CLIENT_ID": "",
                "GOOGLE_CLIENT_SECRET": "",
            },
        )

        response = h.client.get("/api/v1/auth/google/login")

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "sign_in_not_configured"


def test_open_redirects_are_not_possible_through_next():
    with database("sqlite") as db:
        h = Harness(db)

        response = h.sign_in(next_path="//evil.example/x")

        assert response.status_code == 303
        assert response.headers["location"] == f"{FRONTEND_SITE}/"


def test_the_endpoints_are_documented_except_the_callback():
    with database("sqlite") as db:
        paths = Harness(db).client.get("/api/openapi.json").json()["paths"]

    assert "/api/v1/auth/me" in paths
    assert "/api/v1/auth/logout" in paths
    assert "/api/v1/auth/google/login" in paths
    assert "/api/v1/auth/google/callback" not in paths


# ----------------------------------------------------------------
# Dependencies used by other endpoints.


def add_probe_routes(app):
    def private(user: Authenticated = Depends(current_user)):
        return {"who": user.user.email}

    def change(user: Authenticated = Depends(current_user)):
        return {"changed_by": user.user.email}

    def public(actor: Actor = Depends(optional_actor)):
        return {
            "anonymous": actor.user_id is None,
            "role": actor.role.value,
        }

    app.add_api_route("/t/private", private, methods=["GET"])
    app.add_api_route("/t/change", change, methods=["POST"])
    app.add_api_route("/t/public", public, methods=["GET", "POST"])


def test_current_user_needs_a_session_and_checks_the_origin_when_data_changes():
    with database("sqlite") as db:
        h = Harness(db)
        add_probe_routes(h.app)

        assert h.client.get("/t/private").status_code == 401

        unauthenticated_change = h.client.post(
            "/t/change",
            headers={"Origin": FRONTEND_SITE},
        )
        assert unauthenticated_change.status_code == 401

        h.sign_in()

        private = h.client.get("/t/private")
        assert private.json() == {"who": "ana.horvat@unipu.hr"}

        # The configured frontend is allowed to perform authenticated changes.
        frontend_change = h.client.post(
            "/t/change",
            headers={"Origin": FRONTEND_SITE},
        )
        assert frontend_change.json() == {
            "changed_by": "ana.horvat@unipu.hr"
        }

        # The backend origin remains allowed as well.
        backend_change = h.client.post(
            "/t/change",
            headers={"Origin": SITE},
        )
        assert backend_change.json() == {
            "changed_by": "ana.horvat@unipu.hr"
        }

        # Requests without a trusted origin are rejected.
        assert h.client.post("/t/change").status_code == 403

        forged = h.client.post(
            "/t/change",
            headers={"Origin": "https://evil.example"},
        )

        assert forged.status_code == 403
        assert forged.json()["error"]["code"] == "csrf_failed"


def test_optional_actor_is_anonymous_without_a_session_and_checks_the_origin_with_one():
    with database("sqlite") as db:
        h = Harness(db)
        add_probe_routes(h.app)

        assert h.client.get("/t/public").json() == {
            "anonymous": True,
            "role": "student",
        }

        # An anonymous public request does not need an authenticated CSRF check.
        assert h.client.post("/t/public").status_code == 200

        h.sign_in()

        assert h.client.get("/t/public").json() == {
            "anonymous": False,
            "role": "student",
        }

        # Once signed in, the configured frontend origin is accepted.
        frontend_post = h.client.post(
            "/t/public",
            headers={"Origin": FRONTEND_SITE},
        )
        assert frontend_post.status_code == 200

        # A signed-in request without a trusted origin is rejected.
        assert h.client.post("/t/public").status_code == 403

        forged = h.client.post(
            "/t/public",
            headers={"Origin": "https://evil.example"},
        )
        assert forged.status_code == 403
        assert forged.json()["error"]["code"] == "csrf_failed"