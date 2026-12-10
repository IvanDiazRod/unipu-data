"""Google OpenID Connect, authorization code flow with PKCE (F01, FR-1.1 to FR-1.3).

What is checked, and why:

* `state` ties the callback to the browser that started the sign-in (login CSRF). It lives in a short-lived cookie signed with an
  HMAC of SESSION_SECRET, together with the `nonce` and the PKCE `code_verifier`, so no server-side state is needed.
* PKCE (S256) means a stolen authorization code is useless without the verifier.
* The ID token's SIGNATURE is verified against Google's published keys (FR-1.3), with only RS256 accepted (no `none`, no
  HMAC with the public key). Then issuer, audience, expiry, issued-at, `nonce` and a verified email are checked.
* Which accounts may sign in (the `hd` claim, FR-1.3) is decided in `signin.py`, not here: this module only says WHO Google says it is.

The network is injected (`http_post`, `fetch_jwks`), so every rule is tested with keys generated in the tests.
Written for Google; the endpoints below are Google's documented ones.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from jwt.algorithms import RSAAlgorithm

from app.accounts import AccountError
from app.core.settings import Settings

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
CALLBACK_PATH = "/api/v1/auth/google/callback"

ATTEMPT_LIFETIME = timedelta(minutes=10)
CLOCK_LEEWAY = timedelta(seconds=60)
MAX_ID_TOKEN_LENGTH = 8192
MAX_COOKIE_LENGTH = 2048


# ======================================================================================
# Errors
# ======================================================================================


class AuthError(AccountError):
    """Sign-in failed. The client always gets the same short message; `reason` is for the log."""

    status_code, code = 401, "sign_in_failed"
    message = "Sign-in failed. Start again from the sign-in button."

    def __init__(self, reason: str = "") -> None:
        self.reason = reason
        super().__init__()


class InvalidState(AuthError):
    code = "invalid_state"


class InvalidIdToken(AuthError):
    code = "invalid_id_token"


class EmailNotVerified(AuthError):
    status_code, code = 403, "email_not_verified"
    message = "Your Google account's email address is not verified."


class NotConfigured(AccountError):
    status_code, code = 503, "sign_in_not_configured"
    message = "Google sign-in is not configured on this server."


# ======================================================================================
# PKCE and small helpers
# ======================================================================================


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def new_code_verifier() -> str:
    return secrets.token_urlsafe(48)                       # 64 characters, within RFC 7636's 43 to 128


def code_challenge(verifier: str) -> str:
    """The S256 code challenge: BASE64URL(SHA256(verifier)) without padding (RFC 7636)."""
    return b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def sanitize_return_to(value: str | None) -> str:
    """Where to send the person after signing in: a path on THIS site, or `/`. Never another site (open redirect).

    Browsers drop tabs and line breaks inside URLs and treat `\\` like `/`, so `/\\t/evil.com` would become `//evil.com`: any
    control character, backslash, or leading `//` is refused.
    """
    if not value or len(value) > 512 or not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return "/"
    return value


# ======================================================================================
# The state cookie: state, nonce and PKCE verifier, signed
# ======================================================================================


@dataclass(frozen=True)
class OAuthAttempt:
    state: str
    nonce: str
    verifier: str
    return_to: str
    expires_at: datetime


def _signing_key(secret: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), b"unipu-oauth-attempt-v1", hashlib.sha256).digest()


def new_attempt(return_to: str | None, now: datetime) -> OAuthAttempt:
    return OAuthAttempt(state=secrets.token_urlsafe(32), nonce=secrets.token_urlsafe(32), verifier=new_code_verifier(),
                        return_to=sanitize_return_to(return_to), expires_at=now + ATTEMPT_LIFETIME)


def seal_attempt(attempt: OAuthAttempt, secret: str) -> str:
    payload = json.dumps({"s": attempt.state, "n": attempt.nonce, "v": attempt.verifier, "r": attempt.return_to,
                          "e": int(attempt.expires_at.timestamp())}, separators=(",", ":")).encode("utf-8")
    mac = hmac.new(_signing_key(secret), payload, hashlib.sha256).digest()
    return f"v1.{b64url(payload)}.{b64url(mac)}"


def open_attempt(value: str | None, secret: str, now: datetime) -> OAuthAttempt:
    """The attempt sealed in a cookie, or InvalidState if it was altered, forged, expired or malformed."""
    if not value or len(value) > MAX_COOKIE_LENGTH:
        raise InvalidState("missing or oversized state cookie")
    parts = value.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        raise InvalidState("malformed state cookie")
    try:
        payload, mac = b64url_decode(parts[1]), b64url_decode(parts[2])
    except (ValueError, TypeError):
        raise InvalidState("state cookie is not base64") from None
    expected = hmac.new(_signing_key(secret), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise InvalidState("state cookie signature mismatch")
    try:
        data = json.loads(payload)
        state, nonce, verifier, return_to, expires = data["s"], data["n"], data["v"], data["r"], data["e"]
        if not all(isinstance(x, str) and x for x in (state, nonce, verifier)) or not isinstance(return_to, str) or not isinstance(expires, int):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise InvalidState("state cookie has the wrong content") from None
    expires_at = datetime.fromtimestamp(expires, UTC)
    if now >= expires_at:
        raise InvalidState("sign-in took too long")
    return OAuthAttempt(state, nonce, verifier, sanitize_return_to(return_to), expires_at)


def authorization_url(client_id: str, redirect_uri: str, attempt: OAuthAttempt, allowed_domains: frozenset[str]) -> str:
    """The Google URL to send the browser to. `hd` pre-selects the domain (FR-1.2); with several domains it is `*`
    (any Workspace account), and the backend still enforces the list (FR-1.3)."""
    hd = next(iter(allowed_domains)) if len(allowed_domains) == 1 else "*"
    query = urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": "openid email profile", "state": attempt.state, "nonce": attempt.nonce,
        "code_challenge": code_challenge(attempt.verifier), "code_challenge_method": "S256",
        "hd": hd, "prompt": "select_account",
    })
    return f"{GOOGLE_AUTH_URL}?{query}"


# ======================================================================================
# Google's signing keys
# ======================================================================================


def fetch_jwks(url: str = GOOGLE_JWKS_URL, timeout: float = 5.0) -> dict:
    """Download Google's public keys over HTTPS."""
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:          # certificate verified by default
        data = response.read(1_000_001)
    if len(data) > 1_000_000:
        raise ValueError("key set too large")
    return json.loads(data)


class CachedJwks:
    """Google's keys, cached. An unknown `kid` (Google rotates keys) triggers one refresh, at most once per minute,
    so a flood of tokens with random `kid`s cannot make the server hammer Google."""

    def __init__(self, fetch: Callable[[], dict] = fetch_jwks, ttl: float = 3600.0, min_refetch: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._fetch, self._ttl, self._min_refetch, self._clock = fetch, ttl, min_refetch, clock
        self._keys: dict[str, object] = {}
        self._fetched_at: float | None = None
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        document = self._fetch()
        keys: dict[str, object] = {}
        for jwk in document.get("keys", []) if isinstance(document, dict) else []:
            if not isinstance(jwk, dict) or jwk.get("kty") != "RSA" or jwk.get("use", "sig") != "sig" \
                    or jwk.get("alg", "RS256") != "RS256" or not jwk.get("kid"):
                continue
            try:
                keys[str(jwk["kid"])] = RSAAlgorithm.from_jwk(json.dumps(jwk))
            except Exception:                              # a malformed key must not break the others
                continue
        self._keys, self._fetched_at = keys, self._clock()

    def key_for(self, kid: str):
        with self._lock:
            now = self._clock()
            stale = self._fetched_at is None or now - self._fetched_at >= self._ttl
            if stale or (kid not in self._keys and now - (self._fetched_at or 0) >= self._min_refetch):
                try:
                    self._refresh()
                except Exception as error:                 # network or parse failure: use what we have, if it is enough
                    if kid not in self._keys:
                        raise InvalidIdToken("could not load Google's signing keys") from error
            key = self._keys.get(kid)
            if key is None:
                raise InvalidIdToken("the token was signed with an unknown key")
            return key


# ======================================================================================
# The ID token
# ======================================================================================


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    email_verified: bool
    hd: str | None
    name: str
    picture: str | None


class IdTokenVerifier:
    def __init__(self, client_id: str, jwks: CachedJwks) -> None:
        self.client_id = client_id
        self.jwks = jwks

    def verify(self, id_token: str, expected_nonce: str, now: datetime) -> GoogleIdentity:
        """Verify the signature and every claim; returns who Google says this is. Raises InvalidIdToken or EmailNotVerified."""
        if not isinstance(id_token, str) or not id_token or len(id_token) > MAX_ID_TOKEN_LENGTH:
            raise InvalidIdToken("no id_token, or too long")
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise InvalidIdToken("the token is not a JWT") from None
        if header.get("alg") != "RS256":                                # no "none", no HS256 with the public key
            raise InvalidIdToken(f"unexpected algorithm {header.get('alg')!r}")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise InvalidIdToken("the token has no key id")
        key = self.jwks.key_for(kid)
        try:
            claims = jwt.decode(
                id_token, key=key, algorithms=["RS256"], audience=self.client_id,
                options={"require": ["exp", "iat", "sub", "aud", "iss"],
                         "verify_exp": False, "verify_iat": False, "verify_nbf": False, "verify_iss": False})
        except jwt.PyJWTError as error:                                 # bad signature, wrong audience, missing claims
            raise InvalidIdToken(f"token rejected: {type(error).__name__}") from None

        # Times are checked here, against the injected clock, with a minute of tolerance for clock differences.
        try:
            expires, issued = (datetime.fromtimestamp(float(claims[k]), UTC) for k in ("exp", "iat"))
            not_before = datetime.fromtimestamp(float(claims["nbf"]), UTC) if "nbf" in claims else None
        except (TypeError, ValueError, OverflowError, OSError):
            raise InvalidIdToken("the token has invalid times") from None
        if now >= expires + CLOCK_LEEWAY:
            raise InvalidIdToken("the token has expired")
        if issued > now + CLOCK_LEEWAY or (not_before is not None and not_before > now + CLOCK_LEEWAY):
            raise InvalidIdToken("the token is not valid yet")
        if claims.get("iss") not in GOOGLE_ISSUERS:
            raise InvalidIdToken("the token was not issued by Google")
        audience = claims.get("aud")
        if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != self.client_id:
            raise InvalidIdToken("the token has several audiences and was not authorised for this client")
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], expected_nonce):
            raise InvalidIdToken("nonce mismatch")

        sub, email = claims.get("sub"), claims.get("email")
        if not isinstance(sub, str) or not sub or len(sub) > 255 or not isinstance(email, str) or "@" not in email:
            raise InvalidIdToken("the token has no usable subject or email")
        verified = claims.get("email_verified")
        if not (verified is True or verified == "true"):                 # not `in (True, ...)`: 1 == True in Python
            raise EmailNotVerified("email_verified is not true")
        hd = claims.get("hd")
        name, picture = claims.get("name"), claims.get("picture")
        return GoogleIdentity(
            sub=sub, email=email.strip().casefold(), email_verified=True,
            hd=hd.strip().casefold() if isinstance(hd, str) and hd.strip() else None,
            name=name.strip()[:200] if isinstance(name, str) else "",
            picture=picture[:500] if isinstance(picture, str) and picture.startswith("https://") else None)


# ======================================================================================
# The whole exchange
# ======================================================================================


def post_form(url: str, data: dict, timeout: float = 10.0) -> dict:
    """POST a form and return the JSON answer (HTTPS, certificate verified). Raises on any failure."""
    body = urllib.parse.urlencode(data).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded",
                                                              "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read(1_000_001))
    except urllib.error.HTTPError as error:                              # Google answers 400 with a JSON error body
        raise ValueError(f"token endpoint answered {error.code}") from None


@dataclass(frozen=True)
class AuthStart:
    url: str
    cookie_value: str
    max_age_seconds: int


class GoogleOidc:
    """Begins and finishes a Google sign-in. `http_post` and `jwks` are injected so tests never touch the network."""

    def __init__(self, settings: Settings, http_post: Callable[..., dict] = post_form, jwks: CachedJwks | None = None) -> None:
        self.settings = settings
        self.http_post = http_post
        self.verifier = IdTokenVerifier(settings.google_client_id, jwks or CachedJwks())

    @property
    def configured(self) -> bool:
        return bool(self.settings.google_client_id and self.settings.google_client_secret)

    @property
    def redirect_uri(self) -> str:
        return self.settings.public_base_url + CALLBACK_PATH

    def start(self, return_to: str | None, now: datetime) -> AuthStart:
        if not self.configured:
            raise NotConfigured()
        attempt = new_attempt(return_to, now)
        url = authorization_url(self.settings.google_client_id, self.redirect_uri, attempt, self.settings.allowed_domains)
        return AuthStart(url, seal_attempt(attempt, self.settings.session_secret), int(ATTEMPT_LIFETIME.total_seconds()))

    def finish(self, code: str | None, state: str | None, cookie_value: str | None, now: datetime) -> tuple[GoogleIdentity, str]:
        """Check the callback and return who signed in and where to send them. Raises AuthError subclasses."""
        if not self.configured:
            raise NotConfigured()
        attempt = open_attempt(cookie_value, self.settings.session_secret, now)
        if not state or not hmac.compare_digest(state, attempt.state):
            raise InvalidState("state does not match the one this browser started with")
        if not code or len(code) > 2048:
            raise InvalidIdToken("no authorization code")
        try:
            answer = self.http_post(GOOGLE_TOKEN_URL, {
                "code": code, "client_id": self.settings.google_client_id, "client_secret": self.settings.google_client_secret,
                "redirect_uri": self.redirect_uri, "grant_type": "authorization_code", "code_verifier": attempt.verifier})
        except Exception as error:
            raise InvalidIdToken("the code could not be exchanged") from error
        identity = self.verifier.verify((answer or {}).get("id_token"), attempt.nonce, now)
        return identity, attempt.return_to
