"""Tests for the FastAPI application wiring.

These tests require the optional API dependencies:
    pip install -e ".[api,dev]"

They do not require a live PostgreSQL or Valkey service. Readiness checks and
schema migrations are replaced with controlled test functions where needed.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.accounts import LastAdmin  # noqa: E402
from app.core.settings import Settings, SettingsError  # noqa: E402
from app.ingest import LoadError  # noqa: E402
from app.main import REQUEST_ID_HEADER, create_app  # noqa: E402
from app.permissions import Forbidden, NotFound, Unauthenticated  # noqa: E402


ENV = {
    "SESSION_SECRET": "s3cret-" + "x" * 40,
    "DATABASE_URL": "postgresql+psycopg://u:dbpass-123@db/unipu",
    "VALKEY_URL": "redis://valkey:6379/0",
}


def make(
    checks: dict[str, Callable[[], object]] | None = None,
) -> tuple[FastAPI, TestClient, io.StringIO]:
    """Create an isolated app, test client and in-memory JSON log stream."""
    stream = io.StringIO()
    settings = Settings.from_env(ENV)
    app = create_app(settings=settings, readiness_checks=checks, log_stream=stream)
    return app, TestClient(app), stream


def read_logs(stream: io.StringIO) -> list[dict]:
    """Decode the JSON log records written by the application."""
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def endpoint_that_raises(error: Exception) -> Callable[[], None]:
    """Return a zero-argument endpoint that raises the supplied exception.

    The exception is captured by this closure instead of becoming a FastAPI
    endpoint parameter (which FastAPI would otherwise interpret as request data).
    """

    def endpoint() -> None:
        raise error

    return endpoint


def test_liveness_does_not_depend_on_other_services() -> None:
    def database_down() -> None:
        raise ConnectionError("database is unavailable")

    _, client, _ = make({"database": database_down})

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readiness_reports_success_and_hides_service_error_details() -> None:
    _, healthy_client, _ = make({"database": lambda: None})

    healthy_response = healthy_client.get("/readyz")

    assert healthy_response.status_code == 200
    assert healthy_response.json()["status"] == "ok"

    def valkey_down() -> None:
        raise ConnectionError("password=hunter2")

    _, unhealthy_client, _ = make(
        {
            "database": lambda: None,
            "valkey": valkey_down,
        }
    )

    unhealthy_response = unhealthy_client.get("/readyz")

    assert unhealthy_response.status_code == 503
    assert unhealthy_response.json()["checks"]["valkey"]["error"] == "ConnectionError"
    assert "hunter2" not in unhealthy_response.text


def test_request_id_is_generated_echoed_and_invalid_values_are_replaced() -> None:
    _, client, _ = make()

    generated = client.get("/healthz").headers[REQUEST_ID_HEADER]
    supplied = client.get(
        "/healthz",
        headers={REQUEST_ID_HEADER: "client-id-12345"},
    ).headers[REQUEST_ID_HEADER]
    replaced = client.get(
        "/healthz",
        headers={REQUEST_ID_HEADER: "bad id with spaces"},
    ).headers[REQUEST_ID_HEADER]

    assert len(generated) == 32
    assert supplied == "client-id-12345"
    assert replaced != "bad id with spaces"
    assert len(replaced) == 32


def test_security_headers_and_api_responses_are_not_cached() -> None:
    _, client, _ = make()

    health_response = client.get("/healthz")
    meta_response = client.get("/api/v1/meta")

    assert health_response.headers["x-content-type-options"] == "nosniff"
    assert meta_response.headers["cache-control"] == "no-store"


def test_unknown_routes_use_the_standard_error_body() -> None:
    _, client, _ = make()

    response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "not_found",
            "message": "The requested resource was not found.",
        }
    }


def test_wrong_method_uses_the_standard_405_error_body() -> None:
    _, client, _ = make()

    response = client.post("/healthz")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_application_exceptions_are_converted_to_their_http_responses() -> None:
    app, client, _ = make()

    cases = (
        ("/t/not-found", NotFound(), 404, "not_found"),
        ("/t/forbidden", Forbidden(), 403, "forbidden"),
        ("/t/unauthenticated", Unauthenticated(), 401, "unauthenticated"),
        ("/t/last-admin", LastAdmin(), 409, "last_admin"),
        (
            "/t/load-error",
            LoadError("unsupported_content", "not a dataset"),
            422,
            "unsupported_content",
        ),
    )

    for path, error, _, _ in cases:
        app.add_api_route(
            path,
            endpoint_that_raises(error),
            methods=["GET"],
            include_in_schema=False,
        )

    for path, _, expected_status, expected_code in cases:
        response = client.get(path)

        assert response.status_code == expected_status
        assert response.json()["error"]["code"] == expected_code


def test_validation_errors_do_not_echo_the_invalid_input() -> None:
    app, client, _ = make()

    @app.get("/t/number", include_in_schema=False)
    def get_number(page: int) -> dict[str, int]:
        return {"page": page}

    secret_input = "super-secret-value"
    response = client.get("/t/number", params={"page": secret_input})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert secret_input not in response.text
    assert response.json()["error"]["details"][0]["field"] == "query.page"


def test_unexpected_errors_return_a_clean_500_and_are_logged() -> None:
    app, _, stream = make()
    client = TestClient(app, raise_server_exceptions=False)

    @app.get("/t/boom", include_in_schema=False)
    def boom() -> None:
        raise RuntimeError("unexpected internal failure")

    response = client.get("/t/boom")

    assert response.status_code == 500
    assert "unexpected internal failure" not in response.text
    assert "Traceback" not in response.text

    request_id = response.json()["error"]["request_id"]
    assert response.headers[REQUEST_ID_HEADER] == request_id

    errors = [record for record in read_logs(stream) if record["message"] == "unhandled error"]
    assert errors
    assert errors[0]["request_id"] == request_id
    assert "RuntimeError" in errors[0]["exception"]


def test_access_logs_redact_email_link_tokens_and_omit_query_strings() -> None:
    _, client, stream = make()

    client.get("/healthz")
    client.get("/api/v1/auth/email-link/TOKEN-123456?password=hunter2")

    requests = [record for record in read_logs(stream) if record["message"] == "request"]

    assert len(requests) == 2
    assert requests[0]["path"] == "/healthz"
    assert requests[0]["status"] == 200
    assert requests[1]["path"] == "/api/v1/auth/email-link/***"
    assert "TOKEN-123456" not in stream.getvalue()
    assert "hunter2" not in stream.getvalue()


def test_openapi_documentation_is_available_at_the_configured_urls() -> None:
    _, client, _ = make()

    docs_response = client.get("/api/docs")
    schema_response = client.get("/api/openapi.json")
    schema = schema_response.json()

    assert docs_response.status_code == 200
    assert schema_response.status_code == 200
    assert "/api/v1/meta" in schema["paths"]
    assert "/healthz" not in schema["paths"]
    assert schema["info"]["title"] == "UNIPU Data API"


def test_meta_returns_the_application_name_version_and_environment() -> None:
    _, client, _ = make()

    response = client.get("/api/v1/meta")

    assert response.status_code == 200
    assert response.json() == {
        "name": "UNIPU Data",
        "version": "0.1.0",
        "environment": "development",
    }


def test_app_creation_fails_fast_when_required_environment_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "development")
    for key in ("SESSION_SECRET", "DATABASE_URL", "VALKEY_URL"):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(SettingsError) as error:
        create_app()

    message = str(error.value)
    for key in ("SESSION_SECRET", "DATABASE_URL", "VALKEY_URL"):
        assert key in message


def test_default_readiness_checks_include_database_migrations_and_valkey() -> None:
    app, _, _ = make()

    assert list(app.state.readiness_checks) == ["database", "migrations", "valkey"]


def test_database_migrations_run_at_startup_only_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.main as main_module

    calls: list[object] = []

    def fake_migrate(database: object) -> list[str]:
        calls.append(database)
        return ["0001_users_and_audit"]

    monkeypatch.setattr(main_module, "migrate", fake_migrate)

    migration_settings = Settings.from_env({**ENV, "AUTO_MIGRATE": "true"})
    app_with_migrations = create_app(
        settings=migration_settings,
        readiness_checks={},
        log_stream=io.StringIO(),
    )

    with TestClient(app_with_migrations) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert calls == [app_with_migrations.state.database]

    normal_settings = Settings.from_env(ENV)
    app_without_migrations = create_app(
        settings=normal_settings,
        readiness_checks={},
        log_stream=io.StringIO(),
    )

    with TestClient(app_without_migrations) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert calls == [app_with_migrations.state.database]