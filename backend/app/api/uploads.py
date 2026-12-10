"""Upload endpoints (SRS section 11): start a chunked upload, send chunks, ask what arrived, cancel, and turn finished uploads into a
new version. Thin adapters over `UploadService`, which is tested without a web framework.

NOT RUN in the environment where this was written (no FastAPI there): `tests/api/test_uploads_api.py` covers it and runs in CI.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, StrictInt, StrictStr
from starlette.concurrency import run_in_threadpool

from app.api.deps import current_user
from app.auth.service import Authenticated
from app.uploads.errors import ChunkTooLarge
from app.uploads.service import UploadService
from app.uploads.views import version_json


def now() -> datetime:
    return datetime.now(UTC)


class StartUpload(BaseModel):
    """Strict types: a size of "100", 1.5 or true is refused instead of being quietly converted."""
    filename: StrictStr
    size: StrictInt


class FinishVersion(BaseModel):
    uploads: list[StrictStr]
    note: StrictStr | None = None


async def read_chunk(request: Request, limit: int) -> bytes:
    """The request body, refusing to hold more than one chunk in memory whatever `Content-Length` claims."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise ChunkTooLarge()
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > limit:
            raise ChunkTooLarge()
    return bytes(data)


def build_uploads_router(service: UploadService) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["uploads"])

    @router.post("/datasets/{dataset_id}/uploads", status_code=201, summary="Start a chunked upload of one file")
    def start(dataset_id: str, body: StartUpload, user: Authenticated = Depends(current_user)) -> dict:
        """Declares the file name and size. The size is reserved from the quota now (413 if it does not fit)."""
        return service.start(user.actor, dataset_id, body.filename, body.size, now()).to_dict()

    @router.get("/uploads/{upload_id}", summary="Which chunks of an upload have arrived (to resume it)")
    def status(upload_id: str, user: Authenticated = Depends(current_user)) -> dict:
        return service.status(user.actor, upload_id, now()).to_dict()

    @router.put("/uploads/{upload_id}/chunks/{n}", summary="Send one chunk (raw bytes)")
    async def put_chunk(upload_id: str, n: int, request: Request, user: Authenticated = Depends(current_user),
                        x_chunk_sha256: str | None = Header(None)) -> dict:
        """The body is the chunk itself (`application/octet-stream`): exactly `chunk_size` bytes, except the last one.
        An optional `X-Chunk-SHA256` header makes the server check the chunk arrived undamaged."""
        data = await read_chunk(request, service.chunk_size)
        result = await run_in_threadpool(service.put_chunk, user.actor, upload_id, n, data, x_chunk_sha256, now())
        return {"n": result.n, "received": result.received, "total": result.total, "complete": result.complete}

    @router.delete("/uploads/{upload_id}", status_code=204, summary="Cancel an upload and give its quota back")
    def abort(upload_id: str, user: Authenticated = Depends(current_user)) -> Response:
        service.abort(user.actor, upload_id, now())
        return Response(status_code=204)

    @router.post("/datasets/{dataset_id}/versions", status_code=201, summary="Turn finished uploads into a new version")
    def finish(dataset_id: str, body: FinishVersion, user: Authenticated = Depends(current_user)) -> dict:
        """All the chunks must have arrived. The files are checked by content; if one is not a dataset it is cancelled and the
        request fails, and the other uploads stay open."""
        result = service.finalize(user.actor, dataset_id, body.uploads, body.note, now())
        return version_json(result.version, result.files)

    return router
