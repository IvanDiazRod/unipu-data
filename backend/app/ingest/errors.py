"""The one error the loader raises: it carries a code and a message that can be shown to the user."""
from __future__ import annotations


class LoadError(Exception):
    """The file cannot be loaded. `message` is written for the person who uploaded it (HTTP 422)."""

    status_code = 422

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)

    def error_payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}
