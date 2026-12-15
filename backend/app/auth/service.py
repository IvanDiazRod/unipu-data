"""The sign-in flow as plain functions of plain values: what comes in (query, cookies, headers)
and what must go out (a redirect, cookies to set), with no web framework in sight.

The FastAPI endpoints only translate a request into these calls and an `HttpResult`
into a response, so everything that matters here is tested directly.

Browser navigations (login, callback) redirect to the configured frontend.
Authentication problems are reported through `/login?error=<code>`.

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

from .cookies import (
    CookieSpec,
    clear_cookie,
    oauth_cookie,
    oauth_cookie_name,
    origin_allowed,
    session_cookie,
    session_cookie_name,
)
from .oidc import GoogleOidc, sanitize_return_to
from .sessions import SessionInfo, Sessions
from .signin import sign_in


log = logging.getLogger("unipu.auth")

LOGIN_PAGE = "/login"


class CsrfFailed(AccountError):
    """Raised when an authenticated state-changing request has an untrusted origin."""

    status_code = 403
    code = "csrf_failed"
    message = "The request did not come from this site."


@dataclass(frozen=True)
class HttpResult:
    """Framework-independent HTTP result."""

    status: int
    location: str | None = None
    cookies: tuple[CookieSpec, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Authenticated:
    """Authenticated user and any session cookie that needs renewal."""

    user: UserRecord
    actor: Actor
    cookies: tuple[CookieSpec, ...]


def public_user(user: UserRecord) -> dict:
    """What the browser may know about the signed-in user.

    No internal Google identity or private authentication flags are exposed.
    """
    return {
        "id": user.id,
        "email": user.email,
        "handle": user.handle,
        "display_name": user.display_name,
        "role": user.role.value,
        "account_type": user.account_type.value,
        "quota_bytes": user.quota_bytes,
        "used_bytes": user.used_bytes,
        "expires_at": (
            user.expires_at.isoformat()
            if user.expires_at
            else None
        ),
    }


class AuthService:
    """Coordinates Google sign-in, application sessions and CSRF validation."""

    def __init__(
        self,
        settings: Settings,
        database: Database,
        google: GoogleOidc,
        users: Users | None = None,
        sessions: Sessions | None = None,
    ) -> None:
        self.settings = settings
        self.database = database
        self.google = google

        self.users = users or Users(settings.role_settings())
        self.sessions = sessions or Sessions(
            self.users,
            settings.session_ttl_days,
        )

    # =========================================================================
    # Helpers
    # =========================================================================

    @property
    def _session_name(self) -> str:
        return session_cookie_name(self.settings)

    @property
    def _oauth_name(self) -> str:
        return oauth_cookie_name(self.settings)

    def _clear(self, name: str) -> CookieSpec:
        return clear_cookie(
            name,
            self.settings.cookie_secure,
        )

    def _frontend_location(self, path: str) -> str:
        """Build a safe absolute URL pointing to the configured frontend.

        The requested path is sanitized again before being combined with
        the frontend origin, preventing open redirects.
        """
        safe_path = sanitize_return_to(path)

        return f"{self.settings.frontend_base_url}{safe_path}"

    def _failure(
        self,
        code: str,
        extra: tuple[CookieSpec, ...] = (),
    ) -> HttpResult:
        """Redirect a failed sign-in to the frontend login page."""
        error_path = (
            f"{LOGIN_PAGE}?{urlencode({'error': code})}"
        )

        return HttpResult(
            302,
            self._frontend_location(error_path),
            (
                self._clear(self._oauth_name),
                *extra,
            ),
        )

    # =========================================================================
    # Browser: start and finish a sign-in
    # =========================================================================

    def login(
        self,
        next_path: str | None,
        now: datetime,
    ) -> HttpResult:
        """Send the browser to Google.

        Google credentials are checked by the OIDC service.
        """
        start = self.google.start(
            next_path,
            now,
        )

        return HttpResult(
            302,
            start.url,
            (
                oauth_cookie(
                    self.settings,
                    start.cookie_value,
                    start.max_age_seconds,
                ),
            ),
        )

    def callback(
        self,
        query: Mapping[str, str],
        cookies: Mapping[str, str],
        now: datetime,
    ) -> HttpResult:
        """Process Google's callback and create a fresh application session.

        On success, the browser returns to the requested frontend path.
        On failure, it returns to the frontend login page with an error code.
        """
        # The user cancelled the authorization or Google refused it.
        if query.get("error"):
            return self._failure("access_denied")

        try:
            identity, destination = self.google.finish(
                query.get("code"),
                query.get("state"),
                cookies.get(self._oauth_name),
                now,
            )

            with self.database.transaction(write=True) as tx:
                result = sign_in(
                    tx,
                    self.users,
                    identity,
                    self.settings.allowed_domains,
                    now,
                )

                # Never retain an old session across a new sign-in.
                self.sessions.revoke(
                    tx,
                    cookies.get(self._session_name),
                )

                token = self.sessions.create(
                    tx,
                    result.user.id,
                    now,
                )

        except AccountError as error:
            log.warning(
                "sign-in refused",
                extra={
                    "fields": {
                        "code": error.code,
                        "reason": getattr(error, "reason", ""),
                    }
                },
            )

            return self._failure(error.code)

        log.info(
            "signed in",
            extra={
                "fields": {
                    "user_id": result.user.id,
                    "created": result.created,
                    "linked": result.linked,
                }
            },
        )

        return HttpResult(
            303,
            self._frontend_location(destination),
            (
                session_cookie(self.settings, token),
                self._clear(self._oauth_name),
            ),
        )

    # =========================================================================
    # API: authenticate, identify user and sign out
    # =========================================================================

    def authenticate(
        self,
        cookies: Mapping[str, str],
        now: datetime,
    ) -> Authenticated | None:
        """Return the authenticated user or None.

        The session cookie is renewed when the sliding idle window is extended.
        """
        token = cookies.get(self._session_name)

        if not token:
            return None

        with self.database.transaction(write=True) as tx:
            info: SessionInfo | None = self.sessions.authenticate(
                tx,
                token,
                now,
            )

        if info is None:
            return None

        renewed = (
            (session_cookie(self.settings, token),)
            if info.refreshed
            else ()
        )

        return Authenticated(
            info.user,
            info.user.to_actor(),
            renewed,
        )

    def me(
        self,
        cookies: Mapping[str, str],
        now: datetime,
    ) -> Authenticated:
        """Return the current user or raise Unauthenticated (HTTP 401)."""
        found = self.authenticate(
            cookies,
            now,
        )

        if found is None:
            raise Unauthenticated()

        return found

    # =========================================================================
    # CSRF protection
    # =========================================================================

    def check_csrf(
        self,
        method: str,
        origin: str | None,
        referer: str | None,
    ) -> None:
        """Validate the origin of authenticated state-changing requests.

        Both the configured backend and frontend origins are trusted.
        Any other origin, or a request without Origin and Referer, is refused.
        """
        allowed = origin_allowed(
            method,
            origin,
            referer,
            self.settings.public_base_url,
            self.settings.frontend_base_url,
        )

        if not allowed:
            raise CsrfFailed()

    def logout(
        self,
        cookies: Mapping[str, str],
        origin: str | None,
        referer: str | None,
    ) -> HttpResult:
        """Revoke the server-side session and clear its browser cookie.

        Signing out more than once is safe.
        """
        self.check_csrf(
            "POST",
            origin,
            referer,
        )

        with self.database.transaction(write=True) as tx:
            self.sessions.revoke(
                tx,
                cookies.get(self._session_name),
            )

        return HttpResult(
            204,
            None,
            (
                self._clear(self._session_name),
            ),
        )

    def dead_session_cookie(self) -> CookieSpec:
        """Return a cookie instruction to clear an invalid session."""
        return self._clear(self._session_name)