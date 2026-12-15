"""A fake Google for the sign-in tests: real RSA keys, real signed ID tokens, no network."""

import json
from datetime import UTC, datetime

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.auth.oidc import CachedJwks, GoogleOidc, open_attempt
from app.core.settings import Settings


NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)

CLIENT_ID = "1234-abc.apps.googleusercontent.com"
SECRET = "s3cret-" + "x" * 40

GOOD = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)

OTHER = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)


# ---------------------------------------------------------------------------
# Development and test configuration
# ---------------------------------------------------------------------------

ENV = {
    "SESSION_SECRET": SECRET,
    "DATABASE_URL": "postgresql+psycopg://u:p@db/unipu",
    "VALKEY_URL": "redis://v:6379/0",
    "GOOGLE_CLIENT_ID": CLIENT_ID,
    "GOOGLE_CLIENT_SECRET": "google-client-secret",
    "PUBLIC_BASE_URL": "http://localhost:8080",
    "FRONTEND_BASE_URL": "http://localhost:5173",
    "ADMIN_EMAILS": "boss@unipu.hr",
}


# ---------------------------------------------------------------------------
# Production configuration
# ---------------------------------------------------------------------------

PRODUCTION = {
    **ENV,
    "ENV": "production",
    "PUBLIC_BASE_URL": "https://data.unipu.hr",
    "FRONTEND_BASE_URL": "https://data.unipu.hr",
    "COOKIE_SECURE": "true",
}


# ---------------------------------------------------------------------------
# Fake Google identity
# ---------------------------------------------------------------------------

BASE_CLAIMS = {
    "iss": "https://accounts.google.com",
    "aud": CLIENT_ID,
    "sub": "g-ana",
    "email": "ana.horvat@unipu.hr",
    "email_verified": True,
    "hd": "unipu.hr",
    "name": "Ana Horvat",
    "iat": int(NOW.timestamp()),
    "exp": int(NOW.timestamp()) + 3600,
}


def pem(key):
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def jwk(key, kid="k1"):
    return {
        **json.loads(RSAAlgorithm.to_jwk(key.public_key())),
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
    }


def sign(claims, key=GOOD, kid="k1"):
    payload = {
        k: v
        for k, v in {**BASE_CLAIMS, **claims}.items()
        if v is not None
    }

    return jwt.encode(
        payload,
        pem(key),
        algorithm="RS256",
        headers={"kid": kid},
    )


# ---------------------------------------------------------------------------
# Fake Google OAuth provider
# ---------------------------------------------------------------------------

class FakeGoogle:
    """Plays Google's token endpoint. Set `claims` (None removes a claim) and `key` before the callback."""

    def __init__(self, settings: Settings):
        self.claims = {}
        self.key = GOOD
        self.requests = []
        self.cookie = None
        self.now = NOW

        self.oidc = GoogleOidc(
            settings,
            http_post=self._token_endpoint,
            jwks=CachedJwks(
                fetch=lambda: {"keys": [jwk(GOOD)]},
            ),
        )

    def _token_endpoint(self, url, data):
        self.requests.append((url, data))

        nonce = open_attempt(
            self.cookie,
            SETTINGS_SECRET,
            self.now,
        ).nonce

        issued = int(self.now.timestamp())

        return {
            "id_token": sign(
                {
                    "nonce": nonce,
                    "iat": issued,
                    "exp": issued + 3600,
                    **self.claims,
                },
                key=self.key,
            )
        }


SETTINGS_SECRET = SECRET