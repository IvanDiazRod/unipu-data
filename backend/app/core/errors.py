"""Error bodies in the format of the SRS (section 11): {"error": {"code": "...", "message": "..."}}.

Pure functions (no web framework) that return `(status, body)`, so every layer answers errors the same
way and the rules can be tested without a server. `main.py` only forwards what these return.
"""
from __future__ import annotations

from app.accounts import AccountError
from app.ingest import LoadError
from app.permissions import AccessDenied

CODES = {
    400: "bad_request", 401: "unauthenticated", 403: "forbidden", 404: "not_found",
    405: "method_not_allowed", 409: "conflict", 413: "payload_too_large", 415: "unsupported_media_type",
    422: "validation_error", 429: "rate_limited", 500: "internal_error", 503: "unavailable",
}
MESSAGES = {
    400: "The request is not valid.", 401: "Sign in is required.", 403: "You do not have permission to do this.",
    404: "The requested resource was not found.", 405: "This method is not allowed for the resource.",
    409: "The request conflicts with the current state.", 413: "The request is too large.",
    415: "This content type is not supported.", 422: "The request is not valid.",
    429: "Too many requests. Try again later.", 500: "Something went wrong on our side.",
    503: "The service is not available right now.",
}


def body(code: str, message: str, **extra) -> dict:
    return {"error": {"code": code, "message": message, **extra}}


def from_exception(exc: BaseException) -> tuple[int, dict] | None:
    """The status and body of one of our own exceptions, or None if it is not one of them."""
    if isinstance(exc, (AccessDenied, AccountError, LoadError)):
        return exc.status_code, exc.error_payload()
    return None


def http_error(status: int, detail: object = None) -> tuple[int, dict]:
    """A plain HTTP error (404, 405, ...). `detail` is ignored: framework messages are not shown to clients."""
    code = CODES.get(status, "http_error" if status < 500 else "internal_error")
    return status, body(code, MESSAGES.get(status, MESSAGES[400] if status < 500 else MESSAGES[500]))


def validation_error(errors: list[dict]) -> tuple[int, dict]:
    """422 with the invalid fields and why. The values sent by the client are never echoed back."""
    details = [{"field": ".".join(str(part) for part in item.get("loc", ())), "message": str(item.get("msg", ""))}
               for item in errors]
    return 422, body(CODES[422], MESSAGES[422], details=details)


def rate_limited(retry_after_seconds: int) -> tuple[int, dict, dict]:
    """429 with the `Retry-After` header required by FR-24.4."""
    retry = max(1, int(retry_after_seconds))
    return 429, body(CODES[429], MESSAGES[429]), {"Retry-After": str(retry)}


def internal_error(request_id: str | None) -> tuple[int, dict]:
    """500 for anything unexpected: no detail is leaked, but the request id lets the log be found."""
    extra = {"request_id": request_id} if request_id else {}
    return 500, body(CODES[500], MESSAGES[500], **extra)
