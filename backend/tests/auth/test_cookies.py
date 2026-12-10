"""Cookie attributes and the Origin check."""
import pytest
from authsupport import ENV, PRODUCTION

from app.auth.cookies import (
    OAUTH_COOKIE, SESSION_COOKIE, CookieSpec, clear_cookie, cookie_name, oauth_cookie, origin_allowed, session_cookie,
    session_cookie_name,
)
from app.core.settings import Settings

DEV, PROD = Settings.from_env(ENV), Settings.from_env(PRODUCTION)


def test_the_session_cookie_has_the_attributes_the_srs_requires():
    """FR-1.5: HttpOnly, Secure, SameSite=Lax, 14 days."""
    cookie = session_cookie(PROD, "token-value")
    assert cookie.header() == "__Host-unipu_session=token-value; Path=/; Max-Age=1209600; Secure; HttpOnly; SameSite=Lax"
    assert cookie.http_only and cookie.secure and cookie.same_site == "Lax" and cookie.max_age == 14 * 86400 and cookie.path == "/"
    assert "Domain" not in cookie.header()                                  # a __Host- cookie must not have one


def test_in_development_over_http_the_cookie_is_not_secure_and_has_no_host_prefix():
    cookie = session_cookie(DEV, "t")
    assert cookie.name == "unipu_session" and not cookie.secure and "Secure" not in cookie.header() and "HttpOnly" in cookie.header()


def test_the_cookie_lifetime_follows_the_configured_idle_window():
    assert session_cookie(Settings.from_env({**ENV, "SESSION_TTL_DAYS": "3"}), "t").max_age == 3 * 86400


def test_the_host_prefix_is_used_exactly_when_the_cookie_is_secure():
    assert cookie_name("x", True) == "__Host-x" and cookie_name("x", False) == "x"
    assert session_cookie_name(PROD) == "__Host-" + SESSION_COOKIE and session_cookie_name(DEV) == SESSION_COOKIE


def test_the_oauth_cookie_is_short_lived_and_just_as_protected():
    cookie = oauth_cookie(PROD, "sealed", 600)
    assert cookie.name == "__Host-" + OAUTH_COOKIE and cookie.max_age == 600 and cookie.http_only and cookie.secure and cookie.same_site == "Lax"


def test_clearing_a_cookie_repeats_its_attributes_with_an_empty_value_and_no_lifetime():
    cleared = clear_cookie("__Host-unipu_session", True)
    assert cleared.value == "" and cleared.max_age == 0 and cleared.secure and cleared.http_only and cleared.path == "/"
    assert cleared.header() == "__Host-unipu_session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax"


def test_starlette_keyword_arguments():
    assert session_cookie(PROD, "t").kwargs() == {"key": "__Host-unipu_session", "value": "t", "max_age": 1209600, "path": "/",
                                                  "secure": True, "httponly": True, "samesite": "lax"}


def test_a_session_only_cookie_has_no_max_age():
    assert "Max-Age" not in CookieSpec("n", "v", None, False).header()


# ---------------------------------------------------------------- the Origin check
SITE = "https://data.unipu.hr"


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "get"])
def test_safe_methods_are_never_checked(method):
    assert origin_allowed(method, "https://evil.example", None, SITE) and origin_allowed(method, None, None, SITE)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "post"])
@pytest.mark.parametrize("origin, referer, expected", [
    (SITE, None, True), (SITE + "/", None, True), ("https://data.unipu.hr:443", None, True), ("HTTPS://DATA.UNIPU.HR", None, True),
    (None, SITE + "/datasets/1", True), (None, SITE, True), (SITE, "https://evil.example/", True),          # Origin decides when present
    ("https://evil.example", SITE, False),                                      # ... even if the Referer looks right
    ("https://evil.example", None, False), ("https://data.unipu.hr.evil.example", None, False),
    ("https://evildata.unipu.hr", None, False), ("https://sub.data.unipu.hr", None, False),
    ("http://data.unipu.hr", None, False),                                     # a downgrade to http is another origin
    ("https://data.unipu.hr:8443", None, False), ("null", None, False), ("", None, False), ("not a url", None, False),
    (None, "https://evil.example/", False), (None, None, False), (None, "", False), (None, "javascript:alert(1)", False),
    ("file:///etc/passwd", None, False), ("https://", None, False),
])
def test_changing_requests_must_come_from_this_site(method, origin, referer, expected):
    assert origin_allowed(method, origin, referer, SITE) is expected


@pytest.mark.parametrize("public_url", ["", "not a url", "ftp://x", "https://"])
def test_a_misconfigured_site_url_refuses_instead_of_allowing_everything(public_url):
    assert origin_allowed("POST", "https://data.unipu.hr", None, public_url) is False


def test_a_site_on_a_custom_port():
    assert origin_allowed("POST", "http://localhost:8080", None, "http://localhost:8080")
    assert not origin_allowed("POST", "http://localhost:9090", None, "http://localhost:8080")
    assert not origin_allowed("POST", "http://localhost", None, "http://localhost:8080")
