"""Error bodies follow the SRS format and never leak internals."""
import json

import pytest

from app.accounts import AccountSuspended, InvalidRole, LastAdmin, TemporaryAccountRole
from app.core import errors
from app.ingest import LoadError
from app.permissions import Forbidden, NotFound, Unauthenticated


def shape_ok(payload):
    assert set(payload) == {"error"} and {"code", "message"} <= set(payload["error"])
    assert isinstance(payload["error"]["code"], str) and isinstance(payload["error"]["message"], str)


@pytest.mark.parametrize(
    "exc, status, code",
    [(NotFound(), 404, "not_found"), (Forbidden(), 403, "forbidden"), (Unauthenticated(), 401, "unauthenticated"),
     (LastAdmin(), 409, "last_admin"), (InvalidRole(), 422, "invalid_role"),
     (TemporaryAccountRole(), 422, "temporary_account_role"), (AccountSuspended(), 409, "account_suspended"),
     (LoadError("unsupported_content", "not a dataset"), 422, "unsupported_content")],
)
def test_our_own_exceptions_map_to_their_status_and_body(exc, status, code):
    got_status, payload = errors.from_exception(exc)
    assert got_status == status and payload["error"]["code"] == code
    shape_ok(payload)


@pytest.mark.parametrize("exc", [ValueError("x"), KeyError("k"), RuntimeError(), Exception("boom")])
def test_other_exceptions_are_not_handled_here(exc):
    assert errors.from_exception(exc) is None


@pytest.mark.parametrize("status, code", [(400, "bad_request"), (401, "unauthenticated"), (403, "forbidden"),
                                          (404, "not_found"), (405, "method_not_allowed"), (409, "conflict"),
                                          (413, "payload_too_large"), (422, "validation_error"), (429, "rate_limited"),
                                          (500, "internal_error"), (503, "unavailable")])
def test_http_errors_have_stable_codes(status, code):
    got_status, payload = errors.http_error(status, "framework detail that must not be shown")
    assert got_status == status and payload["error"]["code"] == code
    assert "framework detail" not in json.dumps(payload) and payload["error"]["message"]
    shape_ok(payload)


def test_unknown_statuses_still_give_a_valid_body():
    status, payload = errors.http_error(418)
    assert status == 418 and payload["error"]["code"] == "http_error"
    assert errors.http_error(507)[1]["error"]["code"] == "internal_error"


def test_not_found_message_does_not_reveal_whether_the_resource_exists():
    _, payload = errors.http_error(404)
    message = payload["error"]["message"].lower()
    assert "private" not in message and "permission" not in message and "exist" not in message


def test_validation_errors_list_the_fields_but_never_the_values():
    raw = [{"loc": ("body", "title"), "msg": "String should have at least 5 characters", "type": "string_too_short",
            "input": "my-secret-password"},
           {"loc": ("query", "page"), "msg": "Input should be a valid integer", "type": "int_parsing", "input": "abc"}]
    status, payload = errors.validation_error(raw)
    assert status == 422 and payload["error"]["code"] == "validation_error"
    assert payload["error"]["details"] == [
        {"field": "body.title", "message": "String should have at least 5 characters"},
        {"field": "query.page", "message": "Input should be a valid integer"}]
    assert "my-secret-password" not in json.dumps(payload) and "abc" not in json.dumps(payload)


def test_validation_errors_with_nothing_listed():
    assert errors.validation_error([])[1]["error"]["details"] == []


@pytest.mark.parametrize("seconds, header", [(30, "30"), (0, "1"), (-5, "1"), (59.9, "59")])
def test_rate_limit_responses_carry_retry_after(seconds, header):
    status, payload, headers = errors.rate_limited(seconds)
    assert status == 429 and headers == {"Retry-After": header} and payload["error"]["code"] == "rate_limited"


def test_internal_errors_leak_nothing_but_the_request_id():
    status, payload = errors.internal_error("req-123")
    assert status == 500
    assert payload == {"error": {"code": "internal_error", "message": "Something went wrong on our side.",
                                 "request_id": "req-123"}}
    assert "request_id" not in errors.internal_error(None)[1]["error"]


def test_the_body_helper_adds_extra_fields():
    assert errors.body("x", "y", hint="z") == {"error": {"code": "x", "message": "y", "hint": "z"}}
