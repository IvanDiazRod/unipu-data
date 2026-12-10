"""The sign-in flow as plain functions of plain values: what comes in (query, cookies, headers) and what must go out (a redirect, cookies
to set), with no web framework in sight. The FastAPI endpoints only translate a request into these calls and an `HttpResult` into a
response, so everything that matters here is tested directly.

Browser navigations (login, callback) answer with redirects, and report problems as `/login?error=<code>` for the web app to show;
API calls (me, logout) answer with the JSON error bodies of the SRS.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlencode

from app.accounts import AccountError
from app.core.settings import Settings
from app.db import Database
from app.db.users import UserRecord, Users
from app.permissions import Actor, Unauthenticated

from .cookies import CookieSpec, clear_cookie, oauth_cookie, oauth_cookie_name, origin_allowed, session_cookie, session_cookie_name
from .oidc import GoogleOidc
from .sessions import SessionInfo, Sessions
from .signin import sign_in

log = logging.getLogger("unipu.auth")
LOGIN_PAGE = "/login"


class CsrfFailed(AccountError):
    status_code, code = 403, "csrf_failed"
    message = "The request did not come from this site."


@dataclass(frozen=True)
class HttpResult:
    status: int
    location: str | None = None
    cookies: tuple[CookieSpec, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Authenticated:
    user: UserRecord
    actor: Actor
    cookies: tuple[CookieSpec, ...]          # the session cookie to renew, when the sliding window was just extended


def public_user(user: UserRecord) -> dict:
    """What the browser may know about the signed-in user. Nothing internal: no Google identity, no flags."""
    return {"id": user.id, "email": user.email, "handle": user.handle, "display_name": user.display_name, "role": user.role.value,
            "account_type": user.account_type.value, "quota_bytes": user.quota_bytes, "used_bytes": user.used_bytes,
            "expires_at": user.expires_at.isoformat() if user.expires_at else None}


class AuthService:
    def __init__(self, settings: Settings, database: Database, google: GoogleOidc, users: Users | None = None,
                 sessions: Sessions | None = None) -> None:
        self.settings = settings
        self.database = database
        self.google = google
        self.users = users or Users(settings.role_settings())
        self.sessions = sessions or Sessions(self.users, settings.session_ttl_days)

    # ---------------------------------------------------------------- helpers
    @property
    def _session_name(self) -> str:
        return session_cookie_name(self.settings)

    @property
    def _oauth_name(self) -> str:
        return oauth_cookie_name(self.settings)

    def _clear(self, name: str) -> CookieSpec:
        return clear_cookie(name, self.settings.cookie_secure)

    def _failure(self, code: str, extra: tuple[CookieSpec, ...] = ()) -> HttpResult:
        return HttpResult(302, f"{LOGIN_PAGE}?{urlencode({'error': code})}", (self._clear(self._oauth_name), *extra))

    # ---------------------------------------------------------------- browser: start and finish a sign-in
    def login(self, next_path: str | None, now: datetime) -> HttpResult:
        """Send the browser to Google. Raises NotConfigured if there are no Google credentials."""
        start = self.google.start(next_path, now)
        return HttpResult(302, start.url, (oauth_cookie(self.settings, start.cookie_value, start.max_age_seconds),))

    def callback(self, query: Mapping[str, str], cookies: Mapping[str, str], now: datetime) -> HttpResult:
        """Google sent the browser back. On success: a fresh session and a redirect to where the person was going."""
        if query.get("error"):                                          # the person cancelled, or Google refused
            return self._failure("access_denied")
        try:
            identity, destination = self.google.finish(query.get("code"), query.get("state"), cookies.get(self._oauth_name), now)
            with self.database.transaction(write=True) as tx:
                result = sign_in(tx, self.users, identity, self.settings.allowed_domains, now)
                self.sessions.revoke(tx, cookies.get(self._session_name))                 # never keep an old session across a sign-in
                token = self.sessions.create(tx, result.user.id, now)
        except AccountError as error:
            log.warning("sign-in refused", extra={"fields": {"code": error.code, "reason": getattr(error, "reason", "")}})
            return self._failure(error.code)
        log.info("signed in", extra={"fields": {"user_id": result.user.id, "created": result.created, "linked": result.linked}})
        return HttpResult(303, destination, (session_cookie(self.settings, token), self._clear(self._oauth_name)))

    # ---------------------------------------------------------------- API: who am I, and sign out
    def authenticate(self, cookies: Mapping[str, str], now: datetime) -> Authenticated | None:
        """The signed-in user behind the request's cookie, or None. Renews the cookie when the sliding window was extended."""
        token = cookies.get(self._session_name)
        if not token:
            return None
        with self.database.transaction(write=True) as tx:
            info: SessionInfo | None = self.sessions.authenticate(tx, token, now)
        if info is None:
            return None
        renewed = (session_cookie(self.settings, token),) if info.refreshed else ()
        return Authenticated(info.user, info.user.to_actor(), renewed)

    def me(self, cookies: Mapping[str, str], now: datetime) -> Authenticated:
        """The current user, or `Unauthenticated` (401). A dead session cookie is cleared by the caller via `HttpResult`."""
        found = self.authenticate(cookies, now)
        if found is None:
            raise Unauthenticated()
        return found

    def check_csrf(self, method: str, origin: str | None, referer: str | None) -> None:
        """For any request that changes data and is authenticated by the cookie. Raises CsrfFailed (403)."""
        if not origin_allowed(method, origin, referer, self.settings.public_base_url):
            raise CsrfFailed()

    def logout(self, cookies: Mapping[str, str], origin: str | None, referer: str | None) -> HttpResult:
        """Sign out: the session is deleted on the server (FR-1.6) and the cookie cleared. Signing out twice is fine."""
        self.check_csrf("POST", origin, referer)
        with self.database.transaction(write=True) as tx:
            self.sessions.revoke(tx, cookies.get(self._session_name))
        return HttpResult(204, None, (self._clear(self._session_name),))

    def dead_session_cookie(self) -> CookieSpec:
        return self._clear(self._session_name)
