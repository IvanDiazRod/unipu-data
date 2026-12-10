"""The sign-in endpoints over HTTP, with a fake Google and a real (SQLite) database. SKIPS itself when FastAPI is not installed
(it was not run in the environment where it was written) and runs in CI."""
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


class Harness:
    def __init__(self, db, env=None):
        self.settings = Settings.from_env(env or ENV)
        self.google = FakeGoogle(self.settings)
        self.app = create_app(self.settings, {}, log_stream=io.StringIO(), google=self.google.oidc, database=db)
        self.client = TestClient(self.app, base_url=SITE, follow_redirects=False)

    def sign_in(self, claims=None, next_path="/datasets"):
        login = self.client.get("/api/v1/auth/google/login", params={"next": next_path})
        assert login.status_code == 302
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        self.google.cookie = self.client.cookies.get("unipu_oauth")
        self.google.now = datetime.now(UTC)                         # the endpoints use the real clock
        self.google.claims = claims or {}
        return self.client.get("/api/v1/auth/google/callback", params={"code": "auth-code", "state": state})


def set_cookies(response):
    return {line.split("=", 1)[0]: line for line in response.headers.get_list("set-cookie")}


def test_login_sends_the_browser_to_google_with_a_protected_attempt_cookie():
    with database("sqlite") as db:
        response = Harness(db).client.get("/api/v1/auth/google/login", params={"next": "/datasets"})
    assert response.status_code == 302 and response.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    attempt = set_cookies(response)["unipu_oauth"].lower()
    assert "httponly" in attempt and "samesite=lax" in attempt and "max-age=600" in attempt and "path=/" in attempt
    assert response.headers["cache-control"] == "no-store"


def test_a_complete_sign_in_me_and_sign_out():
    with database("sqlite") as db:
        h = Harness(db)
        callback = h.sign_in()
        assert callback.status_code == 303 and callback.headers["location"] == "/datasets"
        session = set_cookies(callback)["unipu_session"].lower()
        assert "httponly" in session and "samesite=lax" in session and "max-age=1209600" in session and "path=/" in session
        me = h.client.get("/api/v1/auth/me")
        assert me.status_code == 200 and me.json()["email"] == "ana.horvat@unipu.hr" and me.json()["role"] == "student"
        assert "google" not in str(me.json()).lower() and "g-ana" not in str(me.json())
        out = h.client.post("/api/v1/auth/logout", headers={"Origin": SITE})
        assert out.status_code == 204 and out.content == b""
        assert h.client.get("/api/v1/auth/me").status_code == 401                              # FR-1.6


def test_me_without_a_session_is_a_401_in_the_srs_error_format():
    with database("sqlite") as db:
        h = Harness(db)
        response = h.client.get("/api/v1/auth/me")
        assert response.status_code == 401 and response.json()["error"]["code"] == "unauthenticated"
        h.client.cookies.set("unipu_session", "garbage")
        assert h.client.get("/api/v1/auth/me").status_code == 401


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {}, {"Origin": "null"}, {"Referer": "https://evil.example/x"}])
def test_signing_out_from_another_site_is_refused(headers):
    with database("sqlite") as db:
        h = Harness(db)
        h.sign_in()
        response = h.client.post("/api/v1/auth/logout", headers=headers)
        assert response.status_code == 403 and response.json()["error"]["code"] == "csrf_failed"
        assert h.client.get("/api/v1/auth/me").status_code == 200                             # still signed in


def test_a_forged_state_goes_back_to_the_login_page():
    with database("sqlite") as db:
        h = Harness(db)
        h.client.get("/api/v1/auth/google/login")
        response = h.client.get("/api/v1/auth/google/callback", params={"code": "c", "state": "forged"})
        assert response.status_code == 302 and response.headers["location"] == "/login?error=invalid_state"
        assert h.client.get("/api/v1/auth/me").status_code == 401


def test_an_account_outside_the_domain_goes_back_to_the_login_page_and_gets_no_session():
    with database("sqlite") as db:
        h = Harness(db)
        response = h.sign_in({"hd": None, "email": "someone@gmail.com", "sub": "g-1"})
        assert response.headers["location"] == "/login?error=domain_not_allowed"
        assert "unipu_session" not in set_cookies(response) or "max-age=0" in set_cookies(response)["unipu_session"].lower()
        assert h.client.get("/api/v1/auth/me").status_code == 401


def test_without_google_credentials_login_is_a_503_that_says_so():
    with database("sqlite") as db:
        h = Harness(db, {**ENV, "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""})
        response = h.client.get("/api/v1/auth/google/login")
        assert response.status_code == 503 and response.json()["error"]["code"] == "sign_in_not_configured"


def test_open_redirects_are_not_possible_through_next():
    with database("sqlite") as db:
        h = Harness(db)
        assert h.sign_in(next_path="//evil.example/x").headers["location"] == "/"


def test_the_endpoints_are_documented_except_the_callback():
    with database("sqlite") as db:
        paths = Harness(db).client.get("/api/openapi.json").json()["paths"]
    assert "/api/v1/auth/me" in paths and "/api/v1/auth/logout" in paths and "/api/v1/auth/google/login" in paths
    assert "/api/v1/auth/google/callback" not in paths


# ---------------------------------------------------------------- the dependencies other endpoints will use
def add_probe_routes(app):
    def private(user: Authenticated = Depends(current_user)):
        return {"who": user.user.email}

    def change(user: Authenticated = Depends(current_user)):
        return {"changed_by": user.user.email}

    def public(actor: Actor = Depends(optional_actor)):
        return {"anonymous": actor.user_id is None, "role": actor.role.value}

    app.add_api_route("/t/private", private, methods=["GET"])
    app.add_api_route("/t/change", change, methods=["POST"])
    app.add_api_route("/t/public", public, methods=["GET", "POST"])


def test_current_user_needs_a_session_and_checks_the_origin_when_data_changes():
    with database("sqlite") as db:
        h = Harness(db)
        add_probe_routes(h.app)
        assert h.client.get("/t/private").status_code == 401
        assert h.client.post("/t/change", headers={"Origin": SITE}).status_code == 401
        h.sign_in()
        assert h.client.get("/t/private").json() == {"who": "ana.horvat@unipu.hr"}
        assert h.client.post("/t/change", headers={"Origin": SITE}).json() == {"changed_by": "ana.horvat@unipu.hr"}
        assert h.client.post("/t/change").status_code == 403
        forged = h.client.post("/t/change", headers={"Origin": "https://evil.example"})
        assert forged.status_code == 403 and forged.json()["error"]["code"] == "csrf_failed"


def test_optional_actor_is_anonymous_without_a_session_and_checks_the_origin_with_one():
    with database("sqlite") as db:
        h = Harness(db)
        add_probe_routes(h.app)
        assert h.client.get("/t/public").json() == {"anonymous": True, "role": "student"}
        assert h.client.post("/t/public").status_code == 200                                   # nobody signed in: nothing to forge
        h.sign_in()
        assert h.client.get("/t/public").json() == {"anonymous": False, "role": "student"}
        assert h.client.post("/t/public").status_code == 403
        assert h.client.post("/t/public", headers={"Origin": SITE}).status_code == 200
