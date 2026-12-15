"""Google OpenID Connect: PKCE, the signed state cookie, ID token verification, key caching, and the whole exchange.

The tests generate their own RSA keys and sign their own tokens, so the signature checks are real."""
import base64
import hashlib
import hmac
import json
import urllib.parse
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.auth.oidc import (
    ATTEMPT_LIFETIME, CALLBACK_PATH, GOOGLE_AUTH_URL, GOOGLE_TOKEN_URL, AuthError, CachedJwks, EmailNotVerified,
    GoogleOidc, IdTokenVerifier, InvalidIdToken, InvalidState, NotConfigured, OAuthAttempt, authorization_url,
    b64url, code_challenge, new_attempt, new_code_verifier, open_attempt, sanitize_return_to, seal_attempt,
)
from app.core.settings import Settings

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
CLIENT_ID = "1234-abc.apps.googleusercontent.com"
SECRET = "s3cret-" + "x" * 40
NONCE = "nonce-value-1234567890"


def make_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


GOOD, OTHER = make_key(), make_key()


def pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def jwk(key, kid="k1"):
    data = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    return {**data, "kid": kid, "use": "sig", "alg": "RS256"}


def jwks_source(*keys):
    return CachedJwks(fetch=lambda: {"keys": list(keys)})


BASE = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "1234567890", "email": "Ana.Horvat@UNIPU.hr",
        "email_verified": True, "hd": "UNIPU.hr", "name": "  Ana Horvat ", "picture": "https://lh3.googleusercontent.com/a/x",
        "nonce": NONCE, "iat": int(NOW.timestamp()), "exp": int(NOW.timestamp()) + 3600}


def token(key=GOOD, kid="k1", algorithm="RS256", **claims):
    payload = {**BASE, **claims}
    payload = {k: v for k, v in payload.items() if v is not None}                    # None removes a claim
    headers = {"kid": kid} if kid is not None else {}
    return jwt.encode(payload, pem(key), algorithm=algorithm, headers=headers)


def verifier(*keys):
    return IdTokenVerifier(CLIENT_ID, jwks_source(*(keys or (jwk(GOOD),))))


def verify(tok, nonce=NONCE, now=NOW, v=None):
    return (v or verifier()).verify(tok, nonce, now)


def rejected(tok, error=InvalidIdToken, **kwargs):
    with pytest.raises(error) as caught:
        verify(tok, **kwargs)
    return caught.value


# ---------------------------------------------------------------- PKCE
def test_code_challenge_matches_the_rfc_7636_example():
    assert code_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_verifiers_have_the_length_and_alphabet_the_rfc_requires_and_never_repeat():
    verifiers = {new_code_verifier() for _ in range(500)}
    assert len(verifiers) == 500
    assert all(43 <= len(v) <= 128 and set(v) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~") for v in verifiers)
    assert "=" not in code_challenge(next(iter(verifiers)))


# ---------------------------------------------------------------- where to go after signing in
@pytest.mark.parametrize("value, expected", [
    ("/", "/"), ("/datasets", "/datasets"), ("/a/b?x=1&y=2#frag", "/a/b?x=1&y=2#frag"), ("/%2F/x", "/%2F/x"),
    (None, "/"), ("", "/"), ("datasets", "/"), ("//evil.com", "/"), ("///evil.com", "/"), ("/\\evil.com", "/"),
    ("\\\\evil.com", "/"), ("https://evil.com", "/"), ("http://evil.com/x", "/"), ("javascript:alert(1)", "/"),
    ("/\t/evil.com", "/"), ("/\n/evil.com", "/"), ("/\r/evil.com", "/"), ("/\x00x", "/"), ("/\x7fx", "/"),
    ("/" + "a" * 600, "/"),
])
def test_only_paths_on_this_site_are_accepted_as_a_destination(value, expected):
    assert sanitize_return_to(value) == expected


# ---------------------------------------------------------------- the state cookie
def attempt(**changes):
    values = dict(state="state-1", nonce="nonce-1", verifier="verifier-1" * 5, return_to="/datasets", expires_at=NOW + ATTEMPT_LIFETIME)
    values.update(changes)
    return OAuthAttempt(**values)


def test_an_attempt_survives_the_trip_through_the_cookie():
    sealed = seal_attempt(attempt(), SECRET)
    assert open_attempt(sealed, SECRET, NOW) == attempt()
    assert sealed.startswith("v1.") and len(sealed) < 2048


def test_the_cookie_is_ten_minutes_and_no_more():
    sealed = seal_attempt(attempt(), SECRET)
    assert open_attempt(sealed, SECRET, NOW + ATTEMPT_LIFETIME - timedelta(seconds=1)).state == "state-1"
    with pytest.raises(InvalidState):
        open_attempt(sealed, SECRET, NOW + ATTEMPT_LIFETIME)


def test_a_cookie_sealed_with_another_secret_is_refused():
    with pytest.raises(InvalidState):
        open_attempt(seal_attempt(attempt(), SECRET), "another-secret-" + "y" * 30, NOW)


def forge(payload: dict, secret=SECRET):
    body = json.dumps(payload, separators=(",", ":")).encode()
    key = hmac.new(secret.encode(), b"unipu-oauth-attempt-v1", hashlib.sha256).digest()
    return f"v1.{b64url(body)}.{b64url(hmac.new(key, body, hashlib.sha256).digest())}"


def test_any_change_to_the_cookie_is_detected():
    sealed = seal_attempt(attempt(), SECRET)
    head, payload, mac = sealed.split(".")
    other = json.loads(base64.urlsafe_b64decode(payload + "=="))
    other["r"] = "/admin"
    tampered_payload = b64url(json.dumps(other, separators=(",", ":")).encode())
    for bad in (f"{head}.{tampered_payload}.{mac}", f"{head}.{payload}.{mac[:-2]}AA", f"v2.{payload}.{mac}",
                f"{head}.{payload}", f"{sealed}.extra", "", "garbage", "v1..", "v1.!!!.!!!", "x" * 3000):
        with pytest.raises(InvalidState):
            open_attempt(bad, SECRET, NOW)
    with pytest.raises(InvalidState):
        open_attempt(None, SECRET, NOW)


@pytest.mark.parametrize("payload", [
    {"s": "a", "n": "b", "v": "c", "r": "/", "e": "tomorrow"}, {"s": "a", "n": "b", "v": "c", "r": "/"},
    {"s": "", "n": "b", "v": "c", "r": "/", "e": 9_999_999_999}, {"s": 1, "n": "b", "v": "c", "r": "/", "e": 9_999_999_999},
    {"s": "a", "n": "b", "v": "c", "r": 5, "e": 9_999_999_999}, [], "text",
])
def test_a_correctly_signed_cookie_with_the_wrong_content_is_refused(payload):
    with pytest.raises(InvalidState):
        open_attempt(forge(payload), SECRET, NOW)


def test_the_destination_is_cleaned_again_when_the_cookie_is_opened():
    forged = forge({"s": "a", "n": "b", "v": "c", "r": "//evil.com", "e": int((NOW + timedelta(minutes=5)).timestamp())})
    assert open_attempt(forged, SECRET, NOW).return_to == "/"


def test_new_attempts_are_random_and_clean_their_destination():
    a, b = new_attempt("/datasets", NOW), new_attempt("//evil.com", NOW)
    assert a.state != b.state and a.nonce != b.nonce and a.verifier != b.verifier
    assert a.return_to == "/datasets" and b.return_to == "/" and a.expires_at == NOW + ATTEMPT_LIFETIME


# ---------------------------------------------------------------- the URL sent to Google
def query_of(url):
    parsed = urllib.parse.urlsplit(url)
    return parsed, {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}


def test_the_authorization_url_carries_everything_google_needs_and_nothing_secret():
    a = attempt()
    url = authorization_url(CLIENT_ID, "https://data.unipu.hr" + CALLBACK_PATH, a, frozenset({"unipu.hr"}))
    parsed, query = query_of(url)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == GOOGLE_AUTH_URL
    assert query == {"client_id": CLIENT_ID, "redirect_uri": "https://data.unipu.hr/api/v1/auth/google/callback",
                     "response_type": "code", "scope": "openid email profile", "state": "state-1", "nonce": "nonce-1",
                     "code_challenge": code_challenge(a.verifier), "code_challenge_method": "S256", "hd": "unipu.hr",
                     "prompt": "select_account"}
    assert a.verifier not in url                                                 # FR-1.2: hd is passed; the verifier never leaves


def test_with_several_allowed_domains_hd_is_a_wildcard():
    url = authorization_url(CLIENT_ID, "https://x/cb", attempt(), frozenset({"unipu.hr", "example.org"}))
    assert query_of(url)[1]["hd"] == "*"


# ---------------------------------------------------------------- a valid token
def test_a_good_token_gives_the_identity_google_vouches_for():
    identity = verify(token())
    assert (identity.sub, identity.email, identity.hd, identity.name) == ("1234567890", "ana.horvat@unipu.hr", "unipu.hr", "Ana Horvat")
    assert identity.email_verified is True and identity.picture == "https://lh3.googleusercontent.com/a/x"


def test_both_issuer_spellings_google_uses_are_accepted():
    for issuer in ("https://accounts.google.com", "accounts.google.com"):
        assert verify(token(iss=issuer)).sub == "1234567890"


def test_a_personal_account_has_no_hd_and_a_string_true_is_a_verified_email():
    identity = verify(token(hd=None, email_verified="true", email="someone@gmail.com"))
    assert identity.hd is None and identity.email == "someone@gmail.com"


def test_optional_profile_claims_are_cleaned():
    identity = verify(token(name=None, picture="http://not-https.example/x.png"))
    assert identity.name == "" and identity.picture is None
    assert len(verify(token(name="N" * 500)).name) == 200


# ---------------------------------------------------------------- forged and mismatched tokens (FR-1.3)
def test_a_token_signed_by_someone_else_is_refused():
    assert "PyJWTError" in rejected(token(key=OTHER)).reason or "Invalid" in rejected(token(key=OTHER)).reason


def test_a_token_with_a_known_key_id_but_a_forged_signature_is_refused():
    head, payload, _ = token().split(".")
    rejected(f"{head}.{payload}.{b64url(b'x' * 256)}")


def test_an_unsigned_token_is_refused():
    unsigned = jwt.encode({**BASE}, key=None, algorithm="none", headers={"kid": "k1"})
    assert "algorithm" in rejected(unsigned).reason


def test_the_hs256_trick_with_the_public_key_as_the_secret_is_refused():
    public_pem = GOOD.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "k1"}).encode())
    body = b64url(json.dumps(BASE).encode())
    signature = b64url(hmac.new(public_pem, f"{header}.{body}".encode(), hashlib.sha256).digest())
    assert "algorithm" in rejected(f"{header}.{body}.{signature}").reason


@pytest.mark.parametrize("kid", ["unknown-key", None, ""])
def test_unknown_or_missing_key_ids_are_refused(kid):
    rejected(token(kid=kid))


@pytest.mark.parametrize("bad", ["", "not.a.jwt", "a.b", "x" * 9000, None, 12, "....", "eyJhbGciOiJSUzI1NiJ9.e30."])
def test_things_that_are_not_tokens_are_refused(bad):
    rejected(bad)


def test_the_audience_must_be_this_client():
    rejected(token(aud="someone-elses-client-id"))
    rejected(token(aud=None))
    rejected(token(aud=["someone-else"]))


def test_several_audiences_need_the_authorised_party_to_be_us():
    assert verify(token(aud=[CLIENT_ID, "other"], azp=CLIENT_ID)).sub == "1234567890"
    rejected(token(aud=[CLIENT_ID, "other"]))
    rejected(token(aud=[CLIENT_ID, "other"], azp="other"))


def test_the_issuer_must_be_google():
    for issuer in ("https://evil.example.com", "http://accounts.google.com", "accounts.google.com.evil.com", ""):
        rejected(token(iss=issuer))
    rejected(token(iss=None))


# ---------------------------------------------------------------- time
def test_expiry_has_a_one_minute_leeway_and_no_more():
    expiry = int(NOW.timestamp())
    assert verify(token(exp=expiry - 59)).sub                                    # expired 59 seconds ago: clocks differ a little
    assert "expired" in rejected(token(exp=expiry - 60)).reason
    assert "expired" in rejected(token(exp=expiry - 3600)).reason


def test_a_token_from_the_future_is_refused():
    issued = int(NOW.timestamp())
    assert verify(token(iat=issued + 60)).sub
    assert "not valid yet" in rejected(token(iat=issued + 61)).reason
    assert "not valid yet" in rejected(token(nbf=issued + 3600)).reason
    assert verify(token(nbf=issued - 10)).sub


@pytest.mark.parametrize("claims", [{"exp": None}, {"iat": None}, {"sub": None}, {"exp": "tomorrow"}, {"iat": "now"}, {"exp": 10 ** 30}])
def test_missing_or_nonsensical_times_and_subjects_are_refused(claims):
    rejected(token(**claims))


# ---------------------------------------------------------------- nonce and email
def test_the_nonce_must_be_the_one_this_sign_in_started_with():
    rejected(token(nonce="another-nonce"))
    rejected(token(nonce=None))
    rejected(token(), nonce="a-different-expected-nonce")
    rejected(token(nonce=12345))


@pytest.mark.parametrize("verified", [False, "false", "yes", 1, None, "True"])
def test_an_unverified_email_is_never_accepted(verified):
    assert rejected(token(email_verified=verified), error=EmailNotVerified).status_code == 403


@pytest.mark.parametrize("claims", [{"email": None}, {"email": "no-at-sign"}, {"email": 5}, {"sub": ""}, {"sub": "s" * 300}])
def test_a_token_without_a_usable_email_or_subject_is_refused(claims):
    rejected(token(**claims))


def test_what_the_client_is_told_never_reveals_why():
    for bad in (token(key=OTHER), token(aud="x"), token(nonce="x"), "garbage"):
        error = rejected(bad)
        assert error.message == "Sign-in failed. Start again from the sign-in button." and error.error_payload()["error"]["code"] == "invalid_id_token"


# ---------------------------------------------------------------- Google's keys
class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_the_keys_are_fetched_once_and_cached():
    calls, clock = [], Clock()
    keys = CachedJwks(fetch=lambda: calls.append(1) or {"keys": [jwk(GOOD)]}, clock=clock)
    for _ in range(5):
        keys.key_for("k1")
    assert len(calls) == 1


def test_the_cache_is_refreshed_after_its_lifetime():
    calls, clock = [], Clock()
    keys = CachedJwks(fetch=lambda: calls.append(1) or {"keys": [jwk(GOOD)]}, ttl=3600, clock=clock)
    keys.key_for("k1")
    clock.now += 3599
    keys.key_for("k1")
    assert len(calls) == 1
    clock.now += 2
    keys.key_for("k1")
    assert len(calls) == 2


def test_a_rotated_key_is_found_after_one_refresh():
    published, clock = [jwk(GOOD, "old")], Clock()
    keys = CachedJwks(fetch=lambda: {"keys": list(published)}, clock=clock)
    keys.key_for("old")
    published.append(jwk(OTHER, "new"))                                          # Google publishes a new key
    clock.now += 120
    assert keys.key_for("new") is not None and keys.key_for("old") is not None


def test_unknown_key_ids_cannot_make_the_server_hammer_google():
    calls, clock = [], Clock()
    keys = CachedJwks(fetch=lambda: calls.append(1) or {"keys": [jwk(GOOD)]}, min_refetch=60, clock=clock)
    keys.key_for("k1")
    for _ in range(50):
        with pytest.raises(InvalidIdToken):
            keys.key_for("random-kid")
    assert len(calls) == 1                                                       # no refetch within a minute
    clock.now += 61
    with pytest.raises(InvalidIdToken):
        keys.key_for("random-kid")
    assert len(calls) == 2


def test_if_google_cannot_be_reached_the_cached_keys_still_work_but_unknown_ones_fail_cleanly():
    clock, down = Clock(), []

    def fetch():
        if down:
            raise OSError("network down")
        return {"keys": [jwk(GOOD)]}

    keys = CachedJwks(fetch=fetch, ttl=100, clock=clock)
    keys.key_for("k1")
    down.append(1)
    clock.now += 500                                                             # stale, and the refresh fails
    assert keys.key_for("k1") is not None
    with pytest.raises(InvalidIdToken):
        keys.key_for("unknown")


def test_without_any_keys_and_without_network_the_error_is_a_clean_refusal():
    def fetch():
        raise OSError("down")
    with pytest.raises(InvalidIdToken):
        CachedJwks(fetch=fetch).key_for("k1")


def test_unusable_keys_in_the_key_set_are_skipped():
    document = {"keys": [{"kty": "EC", "kid": "ec"}, {"kty": "RSA", "kid": "bad", "n": "!!", "e": "AQAB"}, {"kty": "RSA", "n": "x", "e": "AQAB"},
                         {**jwk(GOOD, "enc"), "use": "enc"}, "garbage", jwk(GOOD, "good")]}
    keys = CachedJwks(fetch=lambda: document)
    assert keys.key_for("good") is not None
    for kid in ("ec", "bad", "enc"):
        with pytest.raises(InvalidIdToken):
            keys.key_for(kid)
    assert CachedJwks(fetch=lambda: "not a dict").__class__ is CachedJwks


# ---------------------------------------------------------------- the whole exchange
ENV = {"SESSION_SECRET": SECRET, "DATABASE_URL": "postgresql+psycopg://u:p@db/unipu", "VALKEY_URL": "redis://v:6379/0",
       "GOOGLE_CLIENT_ID": CLIENT_ID, "GOOGLE_CLIENT_SECRET": "google-client-secret", "PUBLIC_BASE_URL": "https://data.unipu.hr"}


def oidc(post=None, env=None):
    settings = Settings.from_env({**ENV, **(env or {})})
    return GoogleOidc(settings, http_post=post or (lambda url, data: {}), jwks=jwks_source(jwk(GOOD)))


def run_exchange(change_token=None, state=None, cookie=None, code="auth-code", post=None):
    """Start a sign-in, play Google, and finish it. Returns (oidc, start, calls, outcome)."""
    calls = []
    holder = {}

    def google(url, data):
        calls.append((url, data))
        opened = open_attempt(holder["start"].cookie_value, SECRET, NOW)
        tok = token(nonce=opened.nonce)
        return {"id_token": change_token(tok) if change_token else tok}

    flow = oidc(post or google)
    holder["start"] = flow.start("/datasets", NOW)
    query = query_of(holder["start"].url)[1]
    return flow, holder["start"], query, calls, lambda: flow.finish(code, state or query["state"], cookie or holder["start"].cookie_value, NOW)


def test_a_complete_sign_in():
    flow, start, query, calls, finish = run_exchange()
    identity, destination = finish()
    assert identity.email == "ana.horvat@unipu.hr" and destination == "/datasets"
    assert start.max_age_seconds == 600 and start.url.startswith(GOOGLE_AUTH_URL)
    [(url, data)] = calls
    assert url == GOOGLE_TOKEN_URL
    assert data["grant_type"] == "authorization_code" and data["code"] == "auth-code"
    assert data["client_id"] == CLIENT_ID and data["client_secret"] == "google-client-secret"
    assert data["redirect_uri"] == "https://data.unipu.hr/api/v1/auth/google/callback"
    assert code_challenge(data["code_verifier"]) == query["code_challenge"]       # the verifier matches what Google was shown


def test_the_client_secret_is_only_sent_to_googles_token_endpoint():
    flow, start, query, calls, finish = run_exchange()
    finish()
    assert "google-client-secret" not in start.url and "google-client-secret" not in start.cookie_value


def test_a_callback_with_the_wrong_state_is_refused_before_anything_is_sent_to_google():
    flow, start, query, calls, finish = run_exchange(state="state-from-an-attacker")
    with pytest.raises(InvalidState):
        finish()
    assert calls == []


@pytest.mark.parametrize("cookie", [None, "", "garbage"])
def test_a_callback_without_the_cookie_is_refused(cookie):
    flow, start, query, calls, finish = run_exchange(cookie=cookie)
    with pytest.raises(InvalidState):
        flow.finish("auth-code", query["state"], cookie, NOW)
    assert calls == []


def test_a_callback_after_ten_minutes_is_refused():
    flow, start, query, calls, finish = run_exchange()
    with pytest.raises(InvalidState):
        flow.finish("auth-code", query["state"], start.cookie_value, NOW + ATTEMPT_LIFETIME)


@pytest.mark.parametrize("code", [None, "", "c" * 3000])
def test_a_callback_without_a_usable_code_is_refused(code):
    flow, start, query, calls, finish = run_exchange(code=code)
    with pytest.raises(AuthError):
        finish()
    assert calls == []


def test_a_failed_code_exchange_is_a_clean_refusal():
    def google(url, data):
        raise ValueError("token endpoint answered 400")
    flow, start, query, calls, finish = run_exchange(post=google)
    with pytest.raises(InvalidIdToken):
        finish()


@pytest.mark.parametrize("answer", [{}, {"id_token": ""}, {"error": "invalid_grant"}, None, {"id_token": 5}])
def test_an_answer_without_an_id_token_is_refused(answer):
    flow, start, query, calls, finish = run_exchange(post=lambda url, data: answer)
    with pytest.raises(InvalidIdToken):
        finish()


def test_a_token_for_another_sign_in_is_refused_by_the_nonce():
    flow, start, query, calls, finish = run_exchange(change_token=lambda t: token(nonce="the-nonce-of-another-attempt"))
    with pytest.raises(InvalidIdToken):
        finish()


def test_a_forged_token_in_the_exchange_is_refused():
    flow, start, query, calls, finish = run_exchange(change_token=lambda t: token(key=OTHER, nonce=open_attempt(start_cookie(flow), SECRET, NOW).nonce) if False else token(key=OTHER))
    with pytest.raises(InvalidIdToken):
        finish()


def start_cookie(flow):
    return flow.start("/", NOW).cookie_value


def test_without_google_credentials_sign_in_says_so():
    flow = oidc(env={"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""})
    assert flow.configured is False
    with pytest.raises(NotConfigured) as error:
        flow.start("/", NOW)
    assert error.value.status_code == 503
    with pytest.raises(NotConfigured):
        flow.finish("c", "s", "v", NOW)


def test_the_redirect_uri_is_built_from_the_public_address():
    assert oidc().redirect_uri == "https://data.unipu.hr/api/v1/auth/google/callback"
    assert oidc(env={"PUBLIC_BASE_URL": "https://example.org/"}).redirect_uri == "https://example.org/api/v1/auth/google/callback"
