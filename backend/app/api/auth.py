"""Sign-in endpoints. Each one only translates between FastAPI and `AuthService` (which is tested without a web framework).

NOT RUN in the environment where this was written (no FastAPI there): `tests/api/test_auth_api.py` covers it and runs in CI.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import RedirectResponse

from app.auth.service import AuthService, HttpResult, public_user


def now() -> datetime:
    return datetime.now(UTC)


def to_response(result: HttpResult) -> Response:
    """An `HttpResult` as a response: a redirect (or an empty body) plus the cookies to set."""
    response = RedirectResponse(result.location, status_code=result.status) if result.location else Response(status_code=result.status)
    for cookie in result.cookies:
        response.set_cookie(**cookie.kwargs())
    return response


def build_auth_router(service: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

    @router.get("/google/login", summary="Start signing in with Google", include_in_schema=True)
    def login(next_path: str | None = Query(None, alias="next", max_length=512)) -> Response:
        """Redirects the browser to Google. `next` is the page to return to afterwards (a path on this site)."""
        return to_response(service.login(next_path, now()))

    @router.get("/google/callback", summary="Where Google sends the browser back", include_in_schema=False)
    def callback(request: Request) -> Response:
        return to_response(service.callback(dict(request.query_params), request.cookies, now()))

    @router.get("/me", summary="The signed-in user")
    def me(request: Request, response: Response) -> dict:
        found = service.me(request.cookies, now())
        for cookie in found.cookies:                                      # the sliding window moved: renew the cookie
            response.set_cookie(**cookie.kwargs())
        return public_user(found.user)

    @router.post("/logout", status_code=204, summary="Sign out")
    def logout(request: Request) -> Response:
        return to_response(service.logout(request.cookies, request.headers.get("origin"), request.headers.get("referer")))

    return router
