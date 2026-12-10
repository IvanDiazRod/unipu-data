"""Structured JSON logs: format, request ids, redaction, idempotent set-up."""
import io
import json
import logging

import pytest

from app.core.logging import (
    JsonFormatter, configure_logging, is_sensitive, redact, request_id_var, safe_path,
)


def capture(level="DEBUG", json_output=True):
    stream = io.StringIO()
    configure_logging(level, json_output, stream)
    return stream


def lines(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def teardown():
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_unipu_handler", False):
            root.removeHandler(handler)


def test_one_json_object_per_line_with_the_standard_fields():
    stream = capture()
    logging.getLogger("unipu.test").info("hello %s", "world")
    teardown()
    [entry] = lines(stream)
    assert entry["level"] == "INFO" and entry["logger"] == "unipu.test" and entry["message"] == "hello world"
    assert entry["ts"].endswith("+00:00") and "T" in entry["ts"]


def test_the_request_id_is_added_when_there_is_one():
    stream = capture()
    token = request_id_var.set("abc123def456")
    try:
        logging.getLogger("unipu.test").warning("inside a request")
    finally:
        request_id_var.reset(token)
    logging.getLogger("unipu.test").warning("outside a request")
    teardown()
    inside, outside = lines(stream)
    assert inside["request_id"] == "abc123def456" and "request_id" not in outside


def test_extra_fields_are_included():
    stream = capture()
    logging.getLogger("unipu.test").info("request", extra={"fields": {"method": "GET", "status": 200, "duration_ms": 3.5}})
    teardown()
    [entry] = lines(stream)
    assert entry["method"] == "GET" and entry["status"] == 200 and entry["duration_ms"] == 3.5


def test_secrets_in_extra_fields_are_masked_at_any_depth():
    stream = capture()
    logging.getLogger("unipu.test").info("x", extra={"fields": {
        "user": "ana", "password": "hunter2", "headers": {"Authorization": "Bearer abc", "accept": "json"},
        "items": [{"api_key": "k-1", "name": "ok"}], "session_cookie": "sid"}})
    teardown()
    [entry] = lines(stream)
    text = json.dumps(entry)
    for secret in ("hunter2", "Bearer abc", "k-1", "sid"):
        assert secret not in text
    assert entry["user"] == "ana" and entry["headers"]["accept"] == "json" and entry["items"][0]["name"] == "ok"
    assert entry["password"] == "***"


@pytest.mark.parametrize("name, sensitive", [("password", True), ("Authorization", True), ("X-Api-Key", False),
                                             ("api_key", True), ("refresh_token", True), ("COOKIE", True),
                                             ("username", False), ("path", False), ("signature", True), (5, False)])
def test_is_sensitive(name, sensitive):
    assert is_sensitive(name) is sensitive


def test_redact_does_not_modify_its_input():
    original = {"password": "p", "nested": {"token": "t", "ok": 1}}
    result = redact(original)
    assert original == {"password": "p", "nested": {"token": "t", "ok": 1}}
    assert result == {"password": "***", "nested": {"token": "***", "ok": 1}}


def test_extra_fields_cannot_overwrite_the_core_fields():
    stream = capture()
    logging.getLogger("unipu.test").info("real message", extra={"fields": {"message": "fake", "level": "FAKE", "ts": "x"}})
    teardown()
    [entry] = lines(stream)
    assert entry["message"] == "real message" and entry["level"] == "INFO"
    assert entry["field_message"] == "fake" and entry["field_level"] == "FAKE"


def test_exceptions_are_logged_with_their_traceback():
    stream = capture()
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("unipu.test").exception("failed")
    teardown()
    [entry] = lines(stream)
    assert "ValueError: boom" in entry["exception"] and "Traceback" in entry["exception"]


def test_unicode_and_non_serialisable_values():
    import datetime
    import pathlib
    stream = capture()
    logging.getLogger("unipu.test").info("Đakovo ✓", extra={"fields": {"when": datetime.datetime(2027, 1, 2), "path": pathlib.Path("/x")}})
    teardown()
    [entry] = lines(stream)
    assert entry["message"] == "Đakovo ✓" and entry["path"] == "/x" and entry["when"].startswith("2027-01-02")
    assert "\\u" not in stream.getvalue()                                  # not escaped: readable in the logs


def test_level_filtering():
    stream = capture(level="WARNING")
    logger = logging.getLogger("unipu.test")
    logger.info("hidden")
    logger.warning("shown")
    teardown()
    assert [e["message"] for e in lines(stream)] == ["shown"]


def test_configuring_twice_does_not_duplicate_lines():
    first = capture()
    second = capture()
    ours = [h for h in logging.getLogger().handlers if getattr(h, "_unipu_handler", False)]
    logging.getLogger("unipu.test").info("once")
    teardown()
    assert len(ours) == 1                                  # the first handler was replaced, not kept next to the new one
    assert first.getvalue() == "" and len(lines(second)) == 1
    assert sum(1 for h in logging.getLogger().handlers if getattr(h, "_unipu_handler", False)) == 0


def test_plain_text_output_for_local_work():
    stream = capture(json_output=False)
    logging.getLogger("unipu.test").info("readable")
    teardown()
    assert "readable" in stream.getvalue() and not stream.getvalue().lstrip().startswith("{")


@pytest.mark.parametrize(
    "path, expected",
    [("/api/v1/auth/email-link/AbC123token", "/api/v1/auth/email-link/***"),
     ("/api/v1/auth/email-link/AbC123token?x=1", "/api/v1/auth/email-link/***?x=1"),
     ("/AUTH/EMAIL-LINK/secret", "/AUTH/EMAIL-LINK/***"),
     ("/api/v1/datasets", "/api/v1/datasets"), ("/healthz", "/healthz")],
)
def test_sign_in_link_tokens_are_hidden_in_paths(path, expected):
    assert safe_path(path) == expected


def test_formatter_can_be_used_directly():
    record = logging.LogRecord("n", logging.INFO, "f.py", 1, "msg %d", (7,), None)
    assert json.loads(JsonFormatter().format(record))["message"] == "msg 7"
