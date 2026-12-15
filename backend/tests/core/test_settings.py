"""Settings from environment variables: validation, production rules, secrets never shown."""
import os

import pytest

from app.accounts import MB
from app.core.settings import Settings, SettingsError

GOOD_SECRET = "s3cret-" + "x" * 40
BASE = {
    "SESSION_SECRET": GOOD_SECRET,
    "DATABASE_URL": "postgresql+psycopg://unipu:dbpass-123@postgres:5432/unipu",
    "VALKEY_URL": "redis://valkey:6379/0",
}

PRODUCTION = {
    **BASE,
    "ENV": "production",
    "PUBLIC_BASE_URL": "https://data.unipu.hr",
    "FRONTEND_BASE_URL": "https://data.unipu.hr",
    "GOOGLE_CLIENT_ID": "id-123",
    "GOOGLE_CLIENT_SECRET": "gsecret-456",
}


def load(**changes):
    env = {**BASE, **{k: v for k, v in changes.items()}}
    return Settings.from_env({k: v for k, v in env.items() if v is not None})


def problems_of(env):
    with pytest.raises(SettingsError) as error:
        Settings.from_env(env)
    return error.value.problems


# ---------------------------------------------------------------- defaults and the SRS values
def test_minimal_valid_environment_gives_the_srs_defaults():
    s = Settings.from_env(BASE)
    assert s.env == "development" and not s.is_production
    assert s.allowed_domains == frozenset({"unipu.hr"}) and s.admin_emails == frozenset()
    assert s.session_ttl_days == 14                                       # FR-1.5
    assert s.student_quota_mb == 500 and s.max_file_mb == 500             # FR-26.1, FR-6.7
    assert s.rate_limit_anonymous_per_minute == 60 and s.rate_limit_key_per_minute == 600   # FR-24.4
    assert s.signed_url_ttl_seconds == 900                                # FR-2.5
    assert s.profile_max_rows == 1_000_000 and s.profile_timeout_seconds == 600    # SRS 6.1, FR-P.1
    assert s.cookie_secure is False and s.log_json is True and s.log_level == "INFO"


def test_settings_are_immutable():
    s = Settings.from_env(BASE)
    with pytest.raises(Exception):
        s.env = "production"


# ---------------------------------------------------------------- required values
@pytest.mark.parametrize("missing", ["SESSION_SECRET", "DATABASE_URL", "VALKEY_URL"])
def test_required_values(missing):
    env = {k: v for k, v in BASE.items() if k != missing}
    assert any(missing in p for p in problems_of(env))


def test_every_problem_is_reported_at_once():
    problems = problems_of({"ENV": "staging", "LOG_LEVEL": "loud", "SESSION_TTL_DAYS": "abc"})
    text = " ".join(problems)
    for name in ("ENV", "LOG_LEVEL", "SESSION_TTL_DAYS", "SESSION_SECRET", "DATABASE_URL", "VALKEY_URL"):
        assert name in text
    assert len(problems) >= 6


def test_the_error_message_lists_the_problems():
    with pytest.raises(SettingsError) as error:
        Settings.from_env({})
    assert "SESSION_SECRET" in str(error.value) and str(error.value).startswith("Invalid configuration")


@pytest.mark.parametrize("secret", ["short", "x" * 31])
def test_session_secret_must_be_long_enough(secret):
    assert any("at least 32" in p for p in problems_of({**BASE, "SESSION_SECRET": secret}))


@pytest.mark.parametrize("url", ["mysql://u:p@h/db", "sqlite:///x.db", "postgres-ish"])
def test_database_url_must_be_postgresql(url):
    assert any("PostgreSQL" in p for p in problems_of({**BASE, "DATABASE_URL": url}))


@pytest.mark.parametrize("url", ["postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"])
def test_postgresql_urls_are_accepted(url):
    assert load(DATABASE_URL=url).database_url == url


@pytest.mark.parametrize("url", ["memcached://x", "localhost:6379"])
def test_valkey_url_scheme(url):
    assert any("VALKEY_URL" in p for p in problems_of({**BASE, "VALKEY_URL": url}))


@pytest.mark.parametrize("url", ["redis://v:6379/0", "rediss://v:6380/1", "valkey://v:6379"])
def test_valkey_urls_are_accepted(url):
    assert load(VALKEY_URL=url).valkey_url == url


# ---------------------------------------------------------------- parsing
@pytest.mark.parametrize("raw, expected", [("true", True), ("1", True), ("YES", True), ("on", True),
                                           ("false", False), ("0", False), ("No", False), ("off", False)])
def test_booleans(raw, expected):
    assert load(LOG_JSON=raw).log_json is expected


def test_invalid_boolean():
    assert any("LOG_JSON" in p for p in problems_of({**BASE, "LOG_JSON": "maybe"}))


@pytest.mark.parametrize("name, value", [("SESSION_TTL_DAYS", "0"), ("SESSION_TTL_DAYS", "400"), ("SMTP_PORT", "70000"),
                                         ("MAX_FILE_MB", "0"), ("SIGNED_URL_TTL_SECONDS", "901"),
                                         ("SIGNED_URL_TTL_SECONDS", "5"), ("STUDENT_QUOTA_MB", "-1"),
                                         ("PROFILE_MAX_ROWS", "10"), ("MAX_FILE_MB", "five")])
def test_numbers_out_of_range_or_not_numbers(name, value):
    assert any(name in p for p in problems_of({**BASE, name: value}))


def test_signed_urls_can_never_live_longer_than_15_minutes():
    assert load(SIGNED_URL_TTL_SECONDS="900").signed_url_ttl_seconds == 900
    assert any("SIGNED_URL_TTL_SECONDS" in p for p in problems_of({**BASE, "SIGNED_URL_TTL_SECONDS": "3600"}))


def test_choices_are_case_insensitive_and_checked():
    assert load(LOG_LEVEL="debug").log_level == "DEBUG" and load(ENV="PRODUCTION", **{k: v for k, v in PRODUCTION.items() if k != "ENV"}).env == "production"
    assert any("STORAGE_BACKEND" in p for p in problems_of({**BASE, "STORAGE_BACKEND": "ftp"}))


def test_surrounding_whitespace_is_ignored():
    s = Settings.from_env({k: f"  {v}  " for k, v in BASE.items()})
    assert s.session_secret == GOOD_SECRET


# ---------------------------------------------------------------- domains and admins (SRS 4)
@pytest.mark.parametrize("raw, expected", [("unipu.hr", {"unipu.hr"}), ("UNIPU.hr, @example.org", {"unipu.hr", "example.org"}),
                                           ("a.hr;b.hr  c.hr", {"a.hr", "b.hr", "c.hr"})])
def test_allowed_domains(raw, expected):
    assert load(ALLOWED_DOMAINS=raw).allowed_domains == frozenset(expected)


def test_invalid_or_empty_domains():
    assert any("invalid domains" in p for p in problems_of({**BASE, "ALLOWED_DOMAINS": "not a domain, localhost"}))
    assert any("at least one domain" in p for p in problems_of({**BASE, "ALLOWED_DOMAINS": ""}))


def test_admin_emails_are_normalised_and_must_belong_to_the_allowed_domains():
    s = load(ADMIN_EMAILS="Boss@UNIPU.hr, ana@unipu.hr")
    assert s.admin_emails == frozenset({"boss@unipu.hr", "ana@unipu.hr"})
    assert any("ADMIN_EMAILS" in p and "gmail.com" in p for p in problems_of({**BASE, "ADMIN_EMAILS": "me@gmail.com"}))
    assert load(ADMIN_EMAILS="x@example.org", ALLOWED_DOMAINS="unipu.hr,example.org").admin_emails == frozenset({"x@example.org"})


# ---------------------------------------------------------------- production rules (NFR-4, FR-1.5, NFR-8)
def test_a_valid_production_environment():
    s = Settings.from_env(PRODUCTION)
    assert s.is_production and s.cookie_secure is True                   # secure cookies are the default in production


@pytest.mark.parametrize(
    "change, fragment",
    [({"PUBLIC_BASE_URL": "http://data.unipu.hr"}, "https"),
     ({"COOKIE_SECURE": "false"}, "COOKIE_SECURE"),
     ({"GOOGLE_CLIENT_ID": ""}, "GOOGLE_CLIENT"),
     ({"GOOGLE_CLIENT_SECRET": ""}, "GOOGLE_CLIENT"),
     ({"SESSION_SECRET": "change-me-" + "x" * 40}, "placeholder"),
     ({"GOOGLE_CLIENT_SECRET": "replace-me"}, "placeholder")],
)
def test_production_refuses_unsafe_configuration(change, fragment):
    assert any(fragment in p for p in problems_of({**PRODUCTION, **change}))


def test_development_is_relaxed():
    s = Settings.from_env({**BASE, "SESSION_SECRET": "change-me-" + "x" * 40})
    assert s.google_client_id == "" and s.public_base_url.startswith("http://")


def test_public_url_must_be_a_url():
    assert any("PUBLIC_BASE_URL" in p for p in problems_of({**BASE, "PUBLIC_BASE_URL": "data.unipu.hr"}))
    assert load(PUBLIC_BASE_URL="https://data.unipu.hr/").public_base_url == "https://data.unipu.hr"


def test_smtp_needs_a_sender():
    assert any("SMTP_FROM" in p for p in problems_of({**BASE, "SMTP_HOST": "smtp.unipu.hr"}))
    assert load(SMTP_HOST="smtp.unipu.hr", SMTP_FROM="no-reply@unipu.hr").smtp_port == 587


# ---------------------------------------------------------------- secrets are never shown
def test_redacted_hides_every_secret_but_keeps_the_rest():
    s = Settings.from_env({**PRODUCTION, "SMTP_PASSWORD": "mailpw", "SMTP_HOST": "smtp", "SMTP_FROM": "a@unipu.hr"})
    shown = s.redacted()
    for name in ("session_secret", "google_client_secret", "smtp_password"):
        assert shown[name] == "***"
    assert "dbpass-123" not in shown["database_url"] and "@postgres:5432/unipu" in shown["database_url"]
    assert shown["env"] == "production" and shown["allowed_domains"] == ["unipu.hr"]


def test_no_secret_appears_in_the_repr_or_str():
    s = Settings.from_env({**PRODUCTION, "SMTP_PASSWORD": "mailpw", "SMTP_HOST": "smtp", "SMTP_FROM": "a@unipu.hr"})
    for text in (repr(s), str(s), f"{s}"):
        for secret in (GOOD_SECRET, "gsecret-456", "mailpw", "dbpass-123"):
            assert secret not in text


def test_empty_secrets_are_not_masked_so_missing_values_are_visible():
    assert Settings.from_env(BASE).redacted()["google_client_secret"] == ""


# ---------------------------------------------------------------- views for the logic modules
def test_role_settings_carry_quotas_in_bytes_and_the_admin_list():
    s = load(ADMIN_EMAILS="boss@unipu.hr", STUDENT_QUOTA_MB="100", INSTRUCTOR_QUOTA_MB="1000", ADMIN_QUOTA_MB="3000")
    roles = s.role_settings()
    assert roles.student_quota_bytes == 100 * MB and roles.instructor_quota_bytes == 1000 * MB
    assert roles.admin_quota_bytes == 3000 * MB and roles.admin_emails == frozenset({"boss@unipu.hr"})


def test_loader_config_carries_the_limits():
    config = load(MAX_FILE_MB="50", PROFILE_MAX_ROWS="5000").loader_config()
    assert config.max_file_bytes == 50 * MB and config.max_rows == 5000


def test_profiling_config_is_the_default_one():
    assert load().profiling_config().match_threshold == 0.95


# ---------------------------------------------------------------- reading the real environment
def test_from_env_reads_the_process_environment_by_default():
    saved = {k: os.environ.get(k) for k in BASE}
    try:
        os.environ.update(BASE)
        assert Settings.from_env().valkey_url == BASE["VALKEY_URL"]
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# ---------------------------------------------------------------- AUTO_MIGRATE
def test_migrations_are_not_applied_automatically_unless_asked():
    assert Settings.from_env(BASE).auto_migrate is False
    assert load(AUTO_MIGRATE="true").auto_migrate is True and load(AUTO_MIGRATE="no").auto_migrate is False
    assert any("AUTO_MIGRATE" in p for p in problems_of({**BASE, "AUTO_MIGRATE": "sometimes"}))
