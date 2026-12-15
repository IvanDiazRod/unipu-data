"""Cookies and the CSRF check, as plain values (the web framework only has to apply them).

* The session cookie is HttpOnly, SameSite=Lax, and Secure whenever the site is served over https,
  which is always in production (FR-1.5). When Secure it gets the `__Host-` prefix, which makes the
  browser refuse it unless it was set over https for exactly this host with path `/` and no `Domain`
  attribute: a sibling subdomain cannot overwrite it.
* SameSite=Lax already keeps the cookie out of cross-site POSTs. For every request that changes data
  and is authenticated by the cookie, `origin_allowed` adds a second, independent check: the browser's
  `Origin` (or `Referer`) must match one of the explicitly trusted origins.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.settings import Settings


SESSION_COOKIE = "unipu_session"
OAUTH_COOKIE = "unipu_oauth"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


# ======================================================================================
# Cookie names and definitions
# ======================================================================================

def cookie_name(base: str, secure: bool) -> str:
    """Add the __Host- prefix when the cookie must be Secure."""
    return f"__Host-{base}" if secure else base


@dataclass(frozen=True)
class CookieSpec:
    """Framework-independent description of a browser cookie."""

    name: str
    value: str
    max_age: int | None
    secure: bool
    http_only: bool = True
    same_site: str = "Lax"
    path: str = "/"

    def header(self) -> str:
        """The `Set-Cookie` header this describes (used in tests and documentation)."""
        parts = [
            f"{self.name}={self.value}",
            f"Path={self.path}",
        ]

        if self.max_age is not None:
            parts.append(f"Max-Age={self.max_age}")

        if self.secure:
            parts.append("Secure")

        if self.http_only:
            parts.append("HttpOnly")

        parts.append(f"SameSite={self.same_site}")

        return "; ".join(parts)

    def kwargs(self) -> dict:
        """The arguments for Starlette's `response.set_cookie(...)`."""
        return {
            "key": self.name,
            "value": self.value,
            "max_age": self.max_age,
            "path": self.path,
            "secure": self.secure,
            "httponly": self.http_only,
            "samesite": self.same_site.lower(),
        }


# ======================================================================================
# Session and OAuth cookies
# ======================================================================================

def session_cookie_name(settings: Settings) -> str:
    """Return the appropriate session cookie name."""
    return cookie_name(SESSION_COOKIE, settings.cookie_secure)


def oauth_cookie_name(settings: Settings) -> str:
    """Return the appropriate OAuth attempt cookie name."""
    return cookie_name(OAUTH_COOKIE, settings.cookie_secure)


def session_cookie(settings: Settings, token: str) -> CookieSpec:
    """Create the session cookie with the configured idle lifetime (FR-1.5)."""
    return CookieSpec(
        session_cookie_name(settings),
        token,
        settings.session_ttl_days * 86400,
        settings.cookie_secure,
    )


def oauth_cookie(settings: Settings, value: str, max_age: int) -> CookieSpec:
    """Create the short-lived cookie used during the Google OAuth flow."""
    return CookieSpec(
        oauth_cookie_name(settings),
        value,
        max_age,
        settings.cookie_secure,
    )


def clear_cookie(name: str, secure: bool) -> CookieSpec:
    """Ask the browser to delete a cookie using the same security attributes."""
    return CookieSpec(
        name=name,
        value="",
        max_age=0,
        secure=secure,
    )


# ======================================================================================
# CSRF protection
# ======================================================================================

def _origin(url: str | None) -> tuple[str, str, int] | None:
    """Return the normalized (scheme, host, port) of an HTTP(S) URL.

    Default ports are filled in. Invalid URLs, unsupported schemes and missing hosts
    return None.
    """
    if not url:
        return None

    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None

    if parts.scheme not in ("http", "https") or not host:
        return None

    default_port = 443 if parts.scheme == "https" else 80

    return (
        parts.scheme.lower(),
        host.lower(),
        port or default_port,
    )


def origin_allowed(
    method: str,
    origin: str | None,
    referer: str | None,
    public_base_url: str,
    frontend_base_url: str | None = None,
) -> bool:
    """Check that an unsafe request comes from an explicitly trusted origin.

    Safe methods (GET, HEAD, OPTIONS) always pass.

    For requests that can change data, the Origin header takes precedence.
    If Origin is absent, Referer is checked instead.

    The backend and frontend origins are trusted independently. A request
    without either header, or from any other origin, is refused.
    """
    if method.upper() in SAFE_METHODS:
        return True

    allowed_origins: set[tuple[str, str, int]] = set()

    for base_url in (public_base_url, frontend_base_url):
        parsed_origin = _origin(base_url)

        if parsed_origin is not None:
            allowed_origins.add(parsed_origin)

    if not allowed_origins:
        return False

    # Origin takes precedence whenever the header is present.
    candidate = origin if origin is not None else referer

    return _origin(candidate) in allowed_origins