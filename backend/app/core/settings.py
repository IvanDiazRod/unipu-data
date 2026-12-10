"""Application settings, read from environment variables (NFR-8: secrets live only in the environment).

Plain standard library, no framework: the same `Settings` is used by the API, the worker and the tests.
`Settings.from_env()` checks everything at start-up and reports ALL the problems at once, so a bad
deployment fails immediately with a clear message instead of at the first request.

Variable names follow the SRS where it names them (ALLOWED_DOMAINS, ADMIN_EMAILS); the rest are listed in
`.env.example`, which a test keeps in step with this file.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from urllib.parse import urlsplit

from app.accounts import MB, RoleSettings, parse_admin_emails
from app.ingest import LoaderConfig
from app.profiling import ProfilingConfig

ENVIRONMENTS = ("development", "test", "production")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
STORAGE_BACKENDS = ("filesystem",)             # "s3" will be added when the storage decision (D1) is made
PLACEHOLDER = re.compile(r"change[-_ ]?me|replace[-_ ]?me|example|placeholder", re.IGNORECASE)
SECRET_FIELDS = ("session_secret", "google_client_secret", "database_url", "smtp_password")


class SettingsError(Exception):
    """One or more settings are missing or invalid. `problems` lists every one of them."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("Invalid configuration:\n  - " + "\n  - ".join(problems))


@dataclass(frozen=True)
class Settings:
    # --- General -------------------------------------------------------------------
    env: str = "development"
    log_level: str = "INFO"
    log_json: bool = True
    public_base_url: str = "http://localhost:8080"
    auto_migrate: bool = False                       # apply database migrations when the API starts

    # --- Access (SRS 4) ------------------------------------------------------------
    allowed_domains: frozenset[str] = frozenset({"unipu.hr"})
    admin_emails: frozenset[str] = frozenset()
    session_secret: str = ""
    session_ttl_days: int = 14                       # FR-1.5: expire after 14 days of inactivity
    cookie_secure: bool = False                      # forced on in production
    google_client_id: str = ""
    google_client_secret: str = ""

    # --- Services --------------------------------------------------------------------
    database_url: str = ""
    valkey_url: str = ""
    storage_backend: str = "filesystem"
    storage_path: str = "/data/storage"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    # --- Quotas and limits (SRS 5.8, 7.2) ---------------------------------------------
    student_quota_mb: int = 500
    instructor_quota_mb: int = 2048
    admin_quota_mb: int = 2048
    max_file_mb: int = 500
    upload_chunk_mb: int = 8                         # size of every upload chunk but the last (nginx must accept at least this much)
    upload_session_hours: int = 24                   # an unfinished upload is cleaned up, and its quota given back, after this
    rate_limit_anonymous_per_minute: int = 60        # FR-24.4
    rate_limit_key_per_minute: int = 600
    signed_url_ttl_seconds: int = 900                # FR-2.5: at most 15 minutes

    # --- Profiling (SRS 6.1) --------------------------------------------------------------
    profile_max_rows: int = 1_000_000
    profile_timeout_seconds: int = 600               # FR-P.1: 10 minutes

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    # ---------------------------------------------------------------- views for the logic modules
    def role_settings(self) -> RoleSettings:
        return RoleSettings(admin_emails=self.admin_emails,
                            student_quota_bytes=self.student_quota_mb * MB,
                            instructor_quota_bytes=self.instructor_quota_mb * MB,
                            admin_quota_bytes=self.admin_quota_mb * MB)

    def loader_config(self) -> LoaderConfig:
        return LoaderConfig(max_rows=self.profile_max_rows, max_file_bytes=self.max_file_mb * MB)

    def profiling_config(self) -> ProfilingConfig:
        return ProfilingConfig()

    # ---------------------------------------------------------------- safe to print
    def redacted(self) -> dict:
        """The settings as a dictionary with every secret masked: this is what may be logged or shown."""
        result = {}
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, frozenset):
                value = sorted(value)
            if item.name in SECRET_FIELDS and value:
                value = _mask(item.name, value)
            result[item.name] = value
        return result

    def __repr__(self) -> str:
        return f"Settings({self.redacted()})"

    # ---------------------------------------------------------------- construction
    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        return _from_env(os.environ if environ is None else environ)


def _mask(name: str, value: str) -> str:
    if name == "database_url":                       # keep the host and database, hide the password
        parts = urlsplit(value)
        if parts.password:
            netloc = parts.netloc.replace(f":{parts.password}@", ":***@")
            return parts._replace(netloc=netloc).geturl()
        return value
    return "***"


# ======================================================================================
# Parsing
# ======================================================================================

_TRUE, _FALSE = {"1", "true", "yes", "on"}, {"0", "false", "no", "off"}


def _from_env(environ: Mapping[str, str]) -> Settings:
    problems: list[str] = []

    def text(name: str, default: str = "") -> str:
        return environ.get(name, default).strip()

    def boolean(name: str, default: bool) -> bool:
        raw = text(name)
        if not raw:
            return default
        if raw.lower() in _TRUE:
            return True
        if raw.lower() in _FALSE:
            return False
        problems.append(f"{name} must be true or false, not {raw!r}")
        return default

    def integer(name: str, default: int, minimum: int = 0, maximum: int | None = None) -> int:
        raw = text(name)
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            problems.append(f"{name} must be a whole number, not {raw!r}")
            return default
        if value < minimum or (maximum is not None and value > maximum):
            bound = f"between {minimum} and {maximum}" if maximum is not None else f"at least {minimum}"
            problems.append(f"{name} must be {bound}, not {value}")
            return default
        return value

    def choice(name: str, default: str, allowed: tuple[str, ...], upper: bool = False) -> str:
        raw = text(name, default)
        raw = raw.upper() if upper else raw.lower()
        if raw not in allowed:
            problems.append(f"{name} must be one of {', '.join(allowed)}, not {raw!r}")
            return default
        return raw

    env = choice("ENV", "development", ENVIRONMENTS)
    production = env == "production"

    domains = frozenset(d.strip().lower().lstrip("@") for d in re.split(r"[,;\s]+", text("ALLOWED_DOMAINS", "unipu.hr")) if d.strip())
    if not domains:
        problems.append("ALLOWED_DOMAINS must list at least one domain (for example unipu.hr)")
    bad_domains = sorted(d for d in domains if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", d))
    if bad_domains:
        problems.append(f"ALLOWED_DOMAINS has invalid domains: {', '.join(bad_domains)}")

    admin_emails = parse_admin_emails(text("ADMIN_EMAILS"))
    outside = sorted(e for e in admin_emails if e.rpartition("@")[2] not in domains)
    if outside:
        problems.append(f"ADMIN_EMAILS must belong to ALLOWED_DOMAINS: {', '.join(outside)}")

    session_secret = text("SESSION_SECRET")
    public_url = text("PUBLIC_BASE_URL", "http://localhost:8080").rstrip("/")
    database_url = text("DATABASE_URL")
    valkey_url = text("VALKEY_URL")
    google_id, google_secret = text("GOOGLE_CLIENT_ID"), text("GOOGLE_CLIENT_SECRET")

    if not session_secret:
        problems.append("SESSION_SECRET is required (generate one: python -c \"import secrets; print(secrets.token_urlsafe(48))\")")
    elif len(session_secret) < 32:
        problems.append("SESSION_SECRET must be at least 32 characters")
    elif production and PLACEHOLDER.search(session_secret):
        problems.append("SESSION_SECRET still has the placeholder value from .env.example")

    if not database_url:
        problems.append("DATABASE_URL is required")
    elif not database_url.startswith(("postgresql://", "postgresql+psycopg://")):
        problems.append("DATABASE_URL must be a PostgreSQL URL (postgresql+psycopg://user:password@host/db)")
    if not valkey_url:
        problems.append("VALKEY_URL is required (for example redis://valkey:6379/0)")
    elif not valkey_url.startswith(("redis://", "rediss://", "valkey://")):
        problems.append("VALKEY_URL must start with redis://, rediss:// or valkey://")

    if urlsplit(public_url).scheme not in ("http", "https") or not urlsplit(public_url).netloc:
        problems.append(f"PUBLIC_BASE_URL must be a full URL such as https://data.unipu.hr, not {public_url!r}")

    cookie_secure = boolean("COOKIE_SECURE", production)
    if production:
        if not public_url.startswith("https://"):
            problems.append("PUBLIC_BASE_URL must use https in production (NFR-4)")
        if not cookie_secure:
            problems.append("COOKIE_SECURE cannot be false in production (FR-1.5)")
        if not google_id or not google_secret:
            problems.append("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are required in production")
        for name, value in (("POSTGRES password in DATABASE_URL", database_url), ("GOOGLE_CLIENT_SECRET", google_secret)):
            if value and PLACEHOLDER.search(value):
                problems.append(f"{name} still has a placeholder value")

    smtp_host = text("SMTP_HOST")
    smtp_port = integer("SMTP_PORT", 587, 1, 65535)
    if smtp_host and not text("SMTP_FROM"):
        problems.append("SMTP_FROM is required when SMTP_HOST is set")

    settings = Settings(
        env=env,
        log_level=choice("LOG_LEVEL", "INFO", LOG_LEVELS, upper=True),
        log_json=boolean("LOG_JSON", True),
        auto_migrate=boolean("AUTO_MIGRATE", False),
        public_base_url=public_url,
        allowed_domains=domains,
        admin_emails=admin_emails,
        session_secret=session_secret,
        session_ttl_days=integer("SESSION_TTL_DAYS", 14, 1, 365),
        cookie_secure=cookie_secure,
        google_client_id=google_id,
        google_client_secret=google_secret,
        database_url=database_url,
        valkey_url=valkey_url,
        storage_backend=choice("STORAGE_BACKEND", "filesystem", STORAGE_BACKENDS),
        storage_path=text("STORAGE_PATH", "/data/storage"),
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=text("SMTP_USER"),
        smtp_password=text("SMTP_PASSWORD"),
        smtp_from=text("SMTP_FROM"),
        student_quota_mb=integer("STUDENT_QUOTA_MB", 500, 0),
        instructor_quota_mb=integer("INSTRUCTOR_QUOTA_MB", 2048, 0),
        admin_quota_mb=integer("ADMIN_QUOTA_MB", 2048, 0),
        max_file_mb=integer("MAX_FILE_MB", 500, 1, 10_240),
        upload_chunk_mb=integer("UPLOAD_CHUNK_MB", 8, 1, 16),
        upload_session_hours=integer("UPLOAD_SESSION_HOURS", 24, 1, 168),
        rate_limit_anonymous_per_minute=integer("RATE_LIMIT_ANONYMOUS_PER_MINUTE", 60, 1),
        rate_limit_key_per_minute=integer("RATE_LIMIT_KEY_PER_MINUTE", 600, 1),
        signed_url_ttl_seconds=integer("SIGNED_URL_TTL_SECONDS", 900, 30, 900),
        profile_max_rows=integer("PROFILE_MAX_ROWS", 1_000_000, 1_000),
        profile_timeout_seconds=integer("PROFILE_TIMEOUT_SECONDS", 600, 10),
    )
    if problems:
        raise SettingsError(problems)
    return settings
