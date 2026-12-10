"""Structured JSON logging (NFR-15) that never writes secrets.

One JSON object per line with the time, level, logger, message, the request id
of the request being served, and any extra fields passed as
``log.info("msg", extra={"fields": {...}})``. Fields whose NAME suggests a
secret (password, token, cookie, authorization, ...) are masked, and a sign-in
link token inside a URL path is hidden (``safe_path``).
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

SENSITIVE_WORDS = (
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "signature",
    "credential",
    "session",
)

MASK = "***"

_RESERVED = {"ts", "level", "logger", "message", "request_id", "exception"}
_HANDLER_MARK = "_unipu_handler"

_TOKEN_PATH = re.compile(r"(?i)(/email-link/)[^/?#]+")


def is_sensitive(name: object) -> bool:
    """Return whether a field name suggests that its value is secret."""
    lowered = str(name).lower()
    return any(word in lowered for word in SENSITIVE_WORDS)


def redact(value: Any, key: object | None = None) -> Any:
    """Return a copy of value with sensitive fields masked recursively."""
    if key is not None and is_sensitive(key):
        return MASK

    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}

    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]

    return value


def safe_path(path: str) -> str:
    """Hide the token of a one-time sign-in link (FR-29.2)."""
    return _TOKEN_PATH.sub(r"\1" + MASK, path)


def json_default(value: Any) -> str:
    """Serialize unsupported values consistently across operating systems."""
    if isinstance(value, PurePath):
        return value.as_posix()

    return str(value)


class JsonFormatter(logging.Formatter):
    """Format log records as structured JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(
                record.created,
                UTC,
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        request_id = request_id_var.get()

        if request_id:
            payload["request_id"] = request_id

        extra = getattr(record, "fields", None)

        if isinstance(extra, dict):
            for key, value in redact(extra).items():
                output_key = (
                    key
                    if key not in _RESERVED
                    else f"field_{key}"
                )
                payload[output_key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(
            payload,
            ensure_ascii=False,
            default=json_default,
        )


def configure_logging(
    level: str = "INFO",
    json_output: bool = True,
    stream=None,
) -> None:
    """Send all logs to stream (stderr by default).

    Safe to call again: it replaces its own handler.
    """
    root = logging.getLogger()

    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(stream or sys.stderr)
    setattr(handler, _HANDLER_MARK, True)

    handler.setFormatter(
        JsonFormatter()
        if json_output
        else logging.Formatter(
            "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
        )
    )

    root.addHandler(handler)
    root.setLevel(level.upper())

    # Third-party loggers must not expose sensitive request URLs.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    logging.getLogger("uvicorn.access").disabled = True