
"""The FastAPI application.

IMPORTANT: this module was written in an environment WITHOUT FastAPI installed, so it has not been
run there. Everything it delegates to (settings, logging, errors, health checks, the permission,
account and loader rules) is tested; the wiring below is covered by `tests/api/`, which skip themselves
when FastAPI is missing and run in CI. Run them locally with `pip install -e ".[dev,api]" && pytest tests/api`.

Start it with: ``uvicorn app.main:create_app --factory``
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.accounts import AccountError
from app.api.auth import build_auth_router
from app.api.datasets import build_datasets_router
from app.api.uploads import build_uploads_router
from app.auth.oidc import GoogleOidc
from app.auth.service import AuthService
from app.core import errors
from app.core.health import run_checks
from app.core.logging import configure_logging, request_id_var, safe_path
from app.core.readiness import readiness_checks_for
from app.core.settings import Settings
from app.db import Database
from app.db.migrate import migrate
from app.ingest import LoadError
from app.permissions import AccessDenied
from app.uploads.service import UploadService
from app.uploads.storage import FilesystemStorage, Storage


REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
log = logging.getLogger("unipu.api")


def _json(
    status: int,
    content: dict,
    headers: dict | None = None,
) -> JSONResponse:
    return JSONResponse(
        content,
        status_code=status,
        headers=headers,
    )


def create_app(
    settings: Settings | None = None,
    readiness_checks: dict | None = None,
    log_stream=None,
    google: GoogleOidc | None = None,
    database: Database | None = None,
    storage: Storage | None = None,
) -> FastAPI:
    """Build the application.

    `readiness_checks` maps a name to a function that raises when a service
    is down; by default they are the real ones (database, pending migrations,
    queue). `google`, `database` and `storage` can be replaced in tests.
    """
    settings = settings or Settings.from_env()

    configure_logging(
        settings.log_level,
        settings.log_json,
        log_stream,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Apply database migrations before the first request when enabled.

        Migrations run under a database lock, so only one instance applies
        them when several containers start simultaneously.
        """
        if settings.auto_migrate:
            applied = await run_in_threadpool(
                migrate,
                app.state.database,
            )
            log.info(
                "migrations checked",
                extra={"fields": {"applied": applied}},
            )

        yield

    app = FastAPI(
        title="UNIPU Data API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )

    # ------------------------------------------------------------------
    # Application state and services
    # ------------------------------------------------------------------
    app.state.settings = settings

    app.state.database = database or Database(
        settings.database_url
    )

    app.state.auth = AuthService(
        settings,
        app.state.database,
        google or GoogleOidc(settings),
    )

    app.state.uploads = UploadService(
        settings,
        app.state.database,
        storage or FilesystemStorage(settings.storage_path),
    )

    app.state.readiness_checks = (
        dict(readiness_checks)
        if readiness_checks is not None
        else readiness_checks_for(settings)
    )

    # ------------------------------------------------------------------
    # Request ID, access logs and security headers
    # ------------------------------------------------------------------
    @app.middleware("http")
    async def request_context(request: Request, call_next):
        incoming = request.headers.get(REQUEST_ID_HEADER, "")

        request_id = (
            incoming
            if _VALID_REQUEST_ID.match(incoming)
            else uuid.uuid4().hex
        )

        request.state.request_id = request_id

        token = request_id_var.set(request_id)
        started = time.perf_counter()
        path = safe_path(request.url.path)

        try:
            try:
                response = await call_next(request)

            except Exception:
                # Unexpected errors become a clean 500 response.
                log.exception(
                    "unhandled error",
                    extra={
                        "fields": {
                            "method": request.method,
                            "path": path,
                        }
                    },
                )

                status, content = errors.internal_error(request_id)
                response = _json(status, content)

            response.headers[REQUEST_ID_HEADER] = request_id
            response.headers["X-Content-Type-Options"] = "nosniff"

            if request.url.path.startswith("/api/v1"):
                response.headers["Cache-Control"] = "no-store"

            log.info(
                "request",
                extra={
                    "fields": {
                        "method": request.method,
                        "path": path,
                        "status": response.status_code,
                        "duration_ms": round(
                            (time.perf_counter() - started) * 1000,
                            1,
                        ),
                    }
                },
            )

            return response

        finally:
            request_id_var.reset(token)

    # ------------------------------------------------------------------
    # Error handlers
    # ------------------------------------------------------------------
    async def handle_own_errors(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        status, content = errors.from_exception(exc)
        return _json(status, content)

    for error_class in (
        AccessDenied,
        AccountError,
        LoadError,
    ):
        app.add_exception_handler(
            error_class,
            handle_own_errors,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        status, content = errors.validation_error(exc.errors())
        return _json(status, content)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        status, content = errors.http_error(
            exc.status_code,
            exc.detail,
        )

        return _json(
            status,
            content,
            getattr(exc, "headers", None),
        )

    # ------------------------------------------------------------------
    # Health checks
    # ------------------------------------------------------------------
    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        """Liveness: the process is up. It never touches other services."""
        return {
            "status": "ok",
            "version": __version__,
        }

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        """Readiness: every required service answers."""
        report = run_checks(app.state.readiness_checks)

        return _json(
            report.http_status,
            report.to_dict(),
        )

    # ------------------------------------------------------------------
    # API v1
    # ------------------------------------------------------------------
    api = APIRouter(
        prefix="/api/v1",
        tags=["meta"],
    )

    @api.get(
        "/meta",
        summary="Name, version and environment of the API",
    )
    async def meta() -> dict:
        return {
            "name": "UNIPU Data",
            "version": __version__,
            "environment": settings.env,
        }

    # ------------------------------------------------------------------
    # Register API routers
    # ------------------------------------------------------------------
    app.include_router(api)

    app.include_router(
        build_auth_router(app.state.auth)
    )

    app.include_router(
        build_datasets_router(app.state.database)
    )

    app.include_router(
        build_uploads_router(app.state.uploads)
    )

    return app