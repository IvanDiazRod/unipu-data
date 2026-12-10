"""Dependencies for endpoints that need to know who is calling.

    @router.post("/datasets")
    def create(user: Authenticated = Depends(current_user)): ...

`current_user` requires a valid session (401 otherwise) and, for requests that change data, a matching Origin (403 otherwise),
because the cookie is sent automatically by the browser. `optional_actor` gives the visitor as an anonymous `Actor` when nobody
is signed in, for endpoints that also serve the public.

NOT RUN in the environment where this was written (no FastAPI there): see `tests/api/test_auth_api.py`.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Request, Response

from app.auth.service import Authenticated, AuthService
from app.permissions import Actor, Unauthenticated


def auth_service(request: Request) -> AuthService:
    return request.app.state.auth


def current_user(request: Request, response: Response) -> Authenticated:
    service = auth_service(request)
    found = service.authenticate(request.cookies, datetime.now(UTC))
    if found is None:
        raise Unauthenticated()
    service.check_csrf(request.method, request.headers.get("origin"), request.headers.get("referer"))
    for cookie in found.cookies:
        response.set_cookie(**cookie.kwargs())
    return found


def optional_actor(request: Request, response: Response) -> Actor:
    found = auth_service(request).authenticate(request.cookies, datetime.now(UTC))
    if found is None:
        return Actor.anonymous()
    auth_service(request).check_csrf(request.method, request.headers.get("origin"), request.headers.get("referer"))
    for cookie in found.cookies:
        response.set_cookie(**cookie.kwargs())
    return found.actor
