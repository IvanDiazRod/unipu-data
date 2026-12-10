"""Cookies and the CSRF check, as plain values (the web framework only has to apply them).

* The session cookie is HttpOnly, SameSite=Lax, and Secure whenever the site is served over https, which is always in production
  (FR-1.5). When Secure it gets the `__Host-` prefix, which makes the browser refuse it unless it was set over https for exactly
  this host with path `/` and no `Domain` attribute: a sibling subdomain cannot overwrite it.
* SameSite=Lax already keeps the cookie out of cross-site POSTs. For every request that changes data and is authenticated by the
  cookie, `origin_allowed` adds a second, independent check: the browser's `Origin` (or `Referer`) must be this site.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.settings import Settings

SESSION_COOKIE = "unipu_session"
OAUTH_COOKIE = "unipu_oauth"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def cookie_name(base: str, secure: bool) -> str:
    return f"__Host-{base}" if secure else base


@dataclass(frozen=True)
class CookieSpec:
    name: str
    value: str
    max_age: int | None
    secure: bool
    http_only: bool = True
    same_site: str = "Lax"
    path: str = "/"

    def header(self) -> str:
        """The `Set-Cookie` header this describes (used in tests and documentation)."""
        parts = [f"{self.name}={self.value}", f"Path={self.path}"]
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
        return {"key": self.name, "value": self.value, "max_age": self.max_age, "path": self.path, "secure": self.secure,
                "httponly": self.http_only, "samesite": self.same_site.lower()}


def session_cookie_name(settings: Settings) -> str:
    return cookie_name(SESSION_COOKIE, settings.cookie_secure)


def oauth_cookie_name(settings: Settings) -> str:
    return cookie_name(OAUTH_COOKIE, settings.cookie_secure)


def session_cookie(settings: Settings, token: str) -> CookieSpec:
    """The cookie that carries the session token; it lasts as long as the idle window (FR-1.5) and is renewed when the session slides."""
    return CookieSpec(session_cookie_name(settings), token, settings.session_ttl_days * 86400, settings.cookie_secure)


def oauth_cookie(settings: Settings, value: str, max_age: int) -> CookieSpec:
    return CookieSpec(oauth_cookie_name(settings), value, max_age, settings.cookie_secure)


def clear_cookie(name: str, secure: bool) -> CookieSpec:
    """Ask the browser to delete a cookie (the attributes must match the ones it was set with)."""
    return CookieSpec(name, "", 0, secure)


# ======================================================================================
# CSRF
# ======================================================================================


def _origin(url: str | None) -> tuple[str, str, int] | None:
    """(scheme, host, port) of a URL, with default ports filled in; None if it is not an http(s) URL with a host."""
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
    return parts.scheme, host.lower(), port or (443 if parts.scheme == "https" else 80)


def origin_allowed(method: str, origin: str | None, referer: str | None, public_base_url: str) -> bool:
    """For a request that changes data: did it come from THIS site? Safe methods (GET, HEAD, OPTIONS) always pass.

    The `Origin` header decides when present (`null`, as sent from sandboxed frames, never matches); otherwise the `Referer`.
    A request with neither is refused: a browser always sends one of them on a cross-site POST.
    """
    if method.upper() in SAFE_METHODS:
        return True
    site = _origin(public_base_url)
    if site is None:
        return False
    if origin is not None:
        return _origin(origin) == site
    return _origin(referer) == site
