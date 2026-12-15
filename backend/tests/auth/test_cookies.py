"""Cookie attributes and the Origin check."""

import pytest

from authsupport import ENV, PRODUCTION

from app.auth.cookies import (
    OAUTH_COOKIE,
    SESSION_COOKIE,
    CookieSpec,
    clear_cookie,
    cookie_name,
    oauth_cookie,
    origin_allowed,
    session_cookie,
    session_cookie_name,
)
from app.core.settings import Settings


DEV = Settings.from_env(ENV)
PROD = Settings.from_env(PRODUCTION)


# ======================================================================================
# Cookie attributes
# ======================================================================================

def test_the_session_cookie_has_the_attributes_the_srs_requires():
    """FR-1.5: HttpOnly, Secure, SameSite=Lax, 14 days."""
    cookie = session_cookie(PROD, "token-value")

    assert cookie.header() == (
        "__Host-unipu_session=token-value; Path=/; Max-Age=1209600; "
        "Secure; HttpOnly; SameSite=Lax"
    )

    assert cookie.http_only
    assert cookie.secure
    assert cookie.same_site == "Lax"
    assert cookie.max_age == 14 * 86400
    assert cookie.path == "/"

    # A __Host- cookie must not have a Domain attribute.
    assert "Domain" not in cookie.header()


def test_in_development_over_http_the_cookie_is_not_secure_and_has_no_host_prefix():
    cookie = session_cookie(DEV, "t")

    assert cookie.name == "unipu_session"
    assert not cookie.secure
    assert "Secure" not in cookie.header()
    assert "HttpOnly" in cookie.header()


def test_the_cookie_lifetime_follows_the_configured_idle_window():
    settings = Settings.from_env({
        **ENV,
        "SESSION_TTL_DAYS": "3",
    })

    assert session_cookie(settings, "t").max_age == 3 * 86400


def test_the_host_prefix_is_used_exactly_when_the_cookie_is_secure():
    assert cookie_name("x", True) == "__Host-x"
    assert cookie_name("x", False) == "x"

    assert session_cookie_name(PROD) == "__Host-" + SESSION_COOKIE
    assert session_cookie_name(DEV) == SESSION_COOKIE


def test_the_oauth_cookie_is_short_lived_and_just_as_protected():
    cookie = oauth_cookie(PROD, "sealed", 600)

    assert cookie.name == "__Host-" + OAUTH_COOKIE
    assert cookie.max_age == 600
    assert cookie.http_only
    assert cookie.secure
    assert cookie.same_site == "Lax"


def test_clearing_a_cookie_repeats_its_attributes_with_an_empty_value_and_no_lifetime():
    cleared = clear_cookie("__Host-unipu_session", True)

    assert cleared.value == ""
    assert cleared.max_age == 0
    assert cleared.secure
    assert cleared.http_only
    assert cleared.path == "/"

    assert cleared.header() == (
        "__Host-unipu_session=; Path=/; Max-Age=0; "
        "Secure; HttpOnly; SameSite=Lax"
    )


def test_starlette_keyword_arguments():
    assert session_cookie(PROD, "t").kwargs() == {
        "key": "__Host-unipu_session",
        "value": "t",
        "max_age": 1209600,
        "path": "/",
        "secure": True,
        "httponly": True,
        "samesite": "lax",
    }


def test_a_session_only_cookie_has_no_max_age():
    cookie = CookieSpec("n", "v", None, False)

    assert "Max-Age" not in cookie.header()


# ======================================================================================
# CSRF: trusted origins
# ======================================================================================

SITE = "https://data.unipu.hr"
FRONTEND = "http://localhost:5173"
BACKEND = "http://localhost:8080"


@pytest.mark.parametrize(
    "method",
    ["GET", "HEAD", "OPTIONS", "get"],
)
def test_safe_methods_are_never_checked(method):
    assert origin_allowed(
        method,
        "https://evil.example",
        None,
        SITE,
    )

    assert origin_allowed(
        method,
        None,
        None,
        SITE,
    )


@pytest.mark.parametrize(
    "method",
    ["POST", "PUT", "PATCH", "DELETE", "post"],
)
@pytest.mark.parametrize(
    "origin, referer, expected",
    [
        (SITE, None, True),
        (SITE + "/", None, True),
        ("https://data.unipu.hr:443", None, True),
        ("HTTPS://DATA.UNIPU.HR", None, True),
        (None, SITE + "/datasets/1", True),
        (None, SITE, True),
        (SITE, "https://evil.example/", True),

        # Origin takes precedence over Referer.
        ("https://evil.example", SITE, False),

        ("https://evil.example", None, False),
        ("https://data.unipu.hr.evil.example", None, False),
        ("https://evildata.unipu.hr", None, False),
        ("https://sub.data.unipu.hr", None, False),
        ("http://data.unipu.hr", None, False),
        ("https://data.unipu.hr:8443", None, False),
        ("null", None, False),
        ("", None, False),
        ("not a url", None, False),
        (None, "https://evil.example/", False),
        (None, None, False),
        (None, "", False),
        (None, "javascript:alert(1)", False),
        ("file:///etc/passwd", None, False),
        ("https://", None, False),
    ],
)
def test_changing_requests_must_come_from_this_site(
    method,
    origin,
    referer,
    expected,
):
    assert origin_allowed(
        method,
        origin,
        referer,
        SITE,
    ) is expected


# ======================================================================================
# CSRF: frontend and backend are independently trusted
# ======================================================================================

@pytest.mark.parametrize(
    "method",
    ["POST", "PUT", "PATCH", "DELETE"],
)
def test_the_configured_frontend_origin_is_allowed(method):
    assert origin_allowed(
        method,
        FRONTEND,
        None,
        DEV.public_base_url,
        DEV.frontend_base_url,
    )


def test_the_frontend_referer_is_allowed_when_origin_is_absent():
    assert origin_allowed(
        "POST",
        None,
        FRONTEND + "/datasets/new",
        DEV.public_base_url,
        DEV.frontend_base_url,
    )


def test_the_backend_origin_remains_allowed_when_frontend_is_configured():
    assert origin_allowed(
        "POST",
        BACKEND,
        None,
        DEV.public_base_url,
        DEV.frontend_base_url,
    )


@pytest.mark.parametrize(
    "origin, referer",
    [
        ("http://localhost:5174", None),
        ("http://localhost:5173.evil.example", None),
        ("http://evil.localhost:5173", None),
        ("https://localhost:5173", None),
        ("http://localhost", None),
        (None, "http://localhost:5174/datasets"),
        (None, "https://localhost:5173/datasets"),
        ("null", FRONTEND + "/datasets"),
        ("http://evil.example", FRONTEND + "/datasets"),
        (None, None),
    ],
)
def test_untrusted_origins_are_rejected_even_with_a_frontend_configured(
    origin,
    referer,
):
    assert not origin_allowed(
        "POST",
        origin,
        referer,
        DEV.public_base_url,
        DEV.frontend_base_url,
    )


def test_a_misconfigured_site_url_refuses_instead_of_allowing_everything():
    invalid_urls = [
        "",
        "not a url",
        "ftp://x",
        "https://",
    ]

    for public_url in invalid_urls:
        assert origin_allowed(
            "POST",
            "https://data.unipu.hr",
            None,
            public_url,
        ) is False


def test_a_site_on_a_custom_port():
    assert origin_allowed(
        "POST",
        BACKEND,
        None,
        BACKEND,
    )

    assert not origin_allowed(
        "POST",
        "http://localhost:9090",
        None,
        BACKEND,
    )

    assert not origin_allowed(
        "POST",
        "http://localhost",
        None,
        BACKEND,
    )


def test_the_frontend_must_be_explicitly_configured():
    # The legacy four-argument call must not implicitly trust localhost:5173.
    assert not origin_allowed(
        "POST",
        FRONTEND,
        None,
        DEV.public_base_url,
    )