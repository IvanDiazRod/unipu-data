"""Chunked, resumable uploads that end in an immutable dataset version (F06; FR-6.7, FR-6.8, FR-26.2).

The flow
    start      declare the file name and size; the size is RESERVED from the owner's quota now (FR-26.2: refused before any byte is sent)
    put_chunk  send the file in chunks of exactly `chunk_size` bytes (the last one is what is left); any order, retries are harmless
    status     which chunks arrived, so an interrupted upload resumes instead of restarting (FR-6.7)
    finalize   one or more finished uploads become the next immutable version of the dataset
    abort / expire   give the reserved quota back and delete what was sent

Invariants worth knowing
* A session's bytes are counted in `users.used_bytes` from `start` until it is aborted or expired (given back, once) or finalised
  (they stay: they are now the version's files). The status change and the refund happen in ONE statement chain per session, so a
  refund can never happen twice.
* Chunks are stored under a key that contains their hash and are never overwritten: a late retry cannot corrupt a file being assembled,
  and every chunk's full SHA-256 is verified again when the file is put together.
* The file's type is checked by its CONTENT (FR-6.8): the first chunk is looked at as soon as it arrives (an `.exe` renamed `.csv` is
  refused before the rest is sent) and the finished file is checked in full before the version exists.
* Only the owner can upload (`Action.UPLOAD_VERSION`); for anybody else a session simply does not exist (404).
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.accounts import MB
from app.core.settings import Settings
from app.db import Database
from app.db.datasets import Datasets
from app.db.uploads import ABORTED, COMPLETED, COMPLETING, EXPIRED, OPEN, UploadRecord, Uploads
from app.db.users import Users
from app.db.versions import FileRecord, NewFile, VersionRecord, Versions
from app.ingest import LoadError
from app.ingest.sniff import SUPPORTED_EXTENSIONS, SUPPORTED_NAMES, identify_binary, inspect_file
from app.permissions import Action, Actor, NotFound, Unauthenticated, dataset_not_found, require

from .errors import (
    ChunkChecksumMismatch, FileTooLarge, InvalidChunk, InvalidUpload, QuotaExceeded, StoredDataChanged, TooManyUploads,
    UploadClosed, UploadExpired, UploadIncomplete,
)
from .storage import Storage

log = logging.getLogger("unipu.uploads")
FIRST_BYTES = 64 * 1024
READ_BLOCK = 1 << 20
SHA256_HEX = 64


def clean_filename(name: object) -> str:
    """A safe display name: no folders, no control characters, at most 200 characters (the extension is kept)."""
    if not isinstance(name, str):
        raise InvalidUpload("The file name must be text.")
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if ch.isprintable()).strip()
    base = " ".join(base.split())
    if not base.strip(". "):                                       # nothing but dots: "", ".", "..", "..."
        raise InvalidUpload("The file needs a name.")
    if len(base) > 200:
        stem, dot, extension = base.rpartition(".")
        base = (stem[: 200 - len(extension) - 1] + dot + extension) if dot and len(extension) < 20 else base[:200]
    return base


def kind_of(filename: str) -> str:
    """The format from the extension; refused if it is not one we read (FR-6.4)."""
    dot = filename.rfind(".")
    extension = filename[dot:].lower() if dot > 0 else ""
    if extension not in SUPPORTED_EXTENSIONS:
        shown = extension or "(none)"
        raise LoadError("unsupported_extension", f"Files of type {shown} are not supported. Supported formats: {SUPPORTED_NAMES}.")
    return SUPPORTED_EXTENSIONS[extension]


def chunk_key(upload_id: str, n: int, sha256: str) -> str:
    return f"uploads/{upload_id}/{n:06d}-{sha256[:16]}"


@dataclass(frozen=True)
class UploadSession:
    upload_id: str
    filename: str
    size: int
    chunk_size: int
    total_chunks: int
    expires_at: datetime
    status: str
    received: tuple[int, ...] = ()

    def to_dict(self) -> dict:
        return {"upload_id": self.upload_id, "filename": self.filename, "size": self.size, "chunk_size": self.chunk_size,
                "total_chunks": self.total_chunks, "expires_at": self.expires_at.isoformat(), "status": self.status,
                "received": list(self.received)}


@dataclass(frozen=True)
class ChunkResult:
    n: int
    received: int
    total: int

    @property
    def complete(self) -> bool:
        return self.received == self.total


@dataclass(frozen=True)
class FinalizeResult:
    version: VersionRecord
    files: list[FileRecord]


class UploadService:
    MAX_OPEN_UPLOADS = 10
    MAX_FILES_PER_VERSION = 20
    MAX_NOTE = 500

    def __init__(self, settings: Settings, database: Database, storage: Storage, users: Users | None = None) -> None:
        self.database = database
        self.storage = storage
        self.users = users or Users(settings.role_settings())
        self.datasets, self.uploads, self.versions = Datasets(), Uploads(), Versions()
        self.chunk_size = settings.upload_chunk_mb * MB
        self.max_file_bytes = settings.max_file_mb * MB
        self.session_ttl = timedelta(hours=settings.upload_session_hours)
        self.loader_config = settings.loader_config()

    # ---------------------------------------------------------------- helpers
    def _signed_in(self, actor: Actor) -> str:
        if actor.user_id is None:
            raise Unauthenticated()
        return str(actor.user_id)

    def _session(self, tx, actor: Actor, upload_id: str, now: datetime) -> UploadRecord:
        """The session, if it is this person's and they may still upload to its dataset; otherwise it does not exist."""
        user_id = self._signed_in(actor)
        upload = self.uploads.get(tx, upload_id)
        if upload is None or upload.owner_id != user_id:
            raise NotFound()
        access = self.datasets.access(tx, upload.dataset_id, now)
        if access is None:
            raise NotFound()
        require(actor, access, Action.UPLOAD_VERSION, now)
        return upload

    def _release(self, tx, upload: UploadRecord, from_status: str, to_status: str) -> bool:
        """End a session and give its bytes back, exactly once: the refund happens only if this call changed the status."""
        if not self.uploads.transition(tx, upload.id, from_status, to_status):
            return False
        self.users.release_bytes(tx, upload.owner_id, upload.declared_size)
        return True

    def _view(self, upload: UploadRecord, received: tuple[int, ...] = ()) -> UploadSession:
        return UploadSession(upload.id, upload.filename, upload.declared_size, upload.chunk_size, upload.total_chunks,
                             upload.expires_at, upload.status, received)

    # ---------------------------------------------------------------- start
    def start(self, actor: Actor, dataset_id: str, filename: object, size: object, now: datetime) -> UploadSession:
        user_id = self._signed_in(actor)
        with self.database.transaction(write=True) as tx:
            access = self.datasets.access(tx, dataset_id, now)
            if access is None:
                raise dataset_not_found()
            require(actor, access, Action.UPLOAD_VERSION, now)
            clean = clean_filename(filename)
            kind_of(clean)
            if not isinstance(size, int) or isinstance(size, bool):
                raise InvalidUpload("The size must be a whole number of bytes.")
            if size < 1:
                raise LoadError("empty_file", f"'{clean}' is empty.")
            if size > self.max_file_bytes:
                raise FileTooLarge(f"This file is {size / MB:.0f} MB; the limit for one file is {self.max_file_bytes // MB} MB.")
            if self.uploads.count_open(tx, user_id, now) >= self.MAX_OPEN_UPLOADS:
                raise TooManyUploads()
            if not self.users.reserve_bytes(tx, user_id, size):                  # FR-26.2: refused BEFORE anything is transferred
                record = self.users.get(tx, user_id)
                left = max(0, record.quota_bytes - record.used_bytes)
                raise QuotaExceeded(f"This file is {size / MB:.1f} MB but you have {left / MB:.1f} MB left of your "
                                    f"{record.quota_bytes / MB:.0f} MB quota.")
            upload = self.uploads.create(tx, dataset_id=dataset_id, owner_id=user_id, filename=clean, kind=kind_of(clean), size=size,
                                         chunk_size=self.chunk_size, now=now, expires_at=now + self.session_ttl)
        return self._view(upload)

    # ---------------------------------------------------------------- chunks
    def put_chunk(self, actor: Actor, upload_id: str, n: object, data: bytes, claimed_sha256: str | None, now: datetime) -> ChunkResult:
        digest = hashlib.sha256(data).hexdigest()
        with self.database.transaction() as tx:
            upload = self._session(tx, actor, upload_id, now)
            self._check_open(upload, now)
            if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n < upload.total_chunks:
                raise InvalidChunk(f"This upload has chunks 0 to {upload.total_chunks - 1}.")
            expected = upload.chunk_length(n)
            if len(data) != expected:
                raise InvalidChunk(f"Chunk {n} must be exactly {expected} bytes, not {len(data)}.")
        if claimed_sha256 is not None and claimed_sha256.strip().lower() != digest:
            raise ChunkChecksumMismatch()
        if n == 0:                                                        # FR-6.8: do not make someone send 500 MB of an .exe
            label = identify_binary(data[:FIRST_BYTES])
            if label:
                self._reject(upload, now)
                raise LoadError("unsupported_content", f"'{upload.filename}' is {label}, not a dataset file. "
                                                       f"Supported formats: {SUPPORTED_NAMES}.")

        key = chunk_key(upload.id, n, digest)
        self.storage.put(key, data)
        with self.database.transaction(write=True) as tx:
            fresh = self.uploads.get(tx, upload.id)
            if fresh is None or fresh.status != OPEN or fresh.expires_at <= now:
                self.storage.delete(key)
                raise UploadClosed()
            previous = self.uploads.chunks(tx, upload.id).get(n)
            self.uploads.add_chunk(tx, upload.id, n, len(data), digest, now)
            received = len(self.uploads.chunks(tx, upload.id))
        if previous is not None and previous.sha256 != digest:             # the chunk was replaced: its old object is garbage
            self.storage.delete(chunk_key(upload.id, n, previous.sha256))
        return ChunkResult(n, received, upload.total_chunks)

    def _check_open(self, upload: UploadRecord, now: datetime) -> None:
        if upload.status != OPEN:
            raise (UploadExpired() if upload.status == EXPIRED else UploadClosed())
        if upload.expires_at <= now:
            raise UploadExpired()

    def _reject(self, upload: UploadRecord, now: datetime) -> None:
        """The file cannot be used: end the session and give the quota back."""
        with self.database.transaction(write=True) as tx:
            self._release(tx, upload, OPEN, ABORTED)
        self.storage.delete_prefix(f"uploads/{upload.id}")

    # ---------------------------------------------------------------- status, abort
    def status(self, actor: Actor, upload_id: str, now: datetime) -> UploadSession:
        with self.database.transaction() as tx:
            upload = self._session(tx, actor, upload_id, now)
            received = tuple(sorted(self.uploads.chunks(tx, upload.id)))
        return self._view(upload, received)

    def abort(self, actor: Actor, upload_id: str, now: datetime) -> None:
        """Cancel an upload and give its quota back. Cancelling twice is fine."""
        with self.database.transaction(write=True) as tx:
            upload = self._session(tx, actor, upload_id, now)
            if upload.status in (ABORTED, EXPIRED):
                return
            if upload.status != OPEN:
                raise UploadClosed("This upload is being finished or is already part of a version.")
            if not self._release(tx, upload, OPEN, ABORTED):
                raise UploadClosed()
        self.storage.delete_prefix(f"uploads/{upload.id}")

    def expire(self, now: datetime, limit: int = 100) -> int:
        """Clean up sessions that were never finished: refund their quota and delete what was sent. For a periodic job."""
        with self.database.transaction() as tx:
            stale = self.uploads.stale(tx, now, limit)
        done = 0
        for upload in stale:
            with self.database.transaction(write=True) as tx:
                changed = self._release(tx, upload, upload.status, EXPIRED)
            if changed:
                self.storage.delete_prefix(f"uploads/{upload.id}")
                done += 1
        return done

    # ---------------------------------------------------------------- finalize
    def finalize(self, actor: Actor, dataset_id: str, upload_ids: object, note: object, now: datetime) -> FinalizeResult:
        user_id = self._signed_in(actor)
        ids = self._check_request(upload_ids, note)
        note = (note or "").strip()

        # 1. Check everything and take hold of the sessions, in one transaction: either all are claimed or none.
        with self.database.transaction(write=True) as tx:
            access = self.datasets.access(tx, dataset_id, now)
            if access is None:
                raise dataset_not_found()
            require(actor, access, Action.UPLOAD_VERSION, now)
            sessions = []
            for upload_id in ids:
                upload = self.uploads.get(tx, upload_id)
                if upload is None or upload.owner_id != user_id or upload.dataset_id != str(dataset_id):
                    raise NotFound()
                self._check_open(upload, now)
                chunks = self.uploads.chunks(tx, upload.id)
                missing = [n for n in range(upload.total_chunks) if n not in chunks]
                if missing:
                    shown = ", ".join(map(str, missing[:10])) + (" ..." if len(missing) > 10 else "")
                    raise UploadIncomplete(f"'{upload.filename}' is missing chunks: {shown}.")
                if not self.uploads.transition(tx, upload.id, OPEN, COMPLETING):
                    raise UploadClosed()
                sessions.append((upload, chunks))

        # 2. Put each file together and check it, outside any transaction (this is the slow part).
        built: list[NewFile] = []
        rejected: set[str] = set()
        try:
            for upload, chunks in sessions:
                try:
                    built.append(self._assemble(upload, chunks, dataset_id, now))
                except LoadError:
                    rejected.add(upload.id)
                    raise
        except BaseException:
            for item in built:
                self.storage.delete(item.storage_key)
            self._restore(sessions, rejected)
            raise

        # 3. Create the version and mark the sessions completed, atomically.
        try:
            with self.database.transaction(write=True) as tx:
                version, files = self.versions.create(tx, dataset_id=dataset_id, created_by=user_id, files=built, now=now, note=note)
                for upload, _ in sessions:
                    if not self.uploads.transition(tx, upload.id, COMPLETING, COMPLETED, version.id):
                        raise UploadClosed("An upload was cancelled or expired while the version was being created.")
                self.datasets.touch(tx, dataset_id, now)
        except BaseException:
            for item in built:
                self.storage.delete(item.storage_key)
            self._restore(sessions, set())
            raise

        for upload, _ in sessions:                                          # the chunks are no longer needed
            try:
                self.storage.delete_prefix(f"uploads/{upload.id}")
            except Exception:                                                # a leftover is harmless and can be cleaned later
                log.warning("could not delete the chunks of an upload", extra={"fields": {"upload_id": upload.id}})
        log.info("version created", extra={"fields": {"dataset_id": str(dataset_id), "version": version.number, "files": len(files)}})
        return FinalizeResult(version, files)

    def _check_request(self, upload_ids: object, note: object) -> list[str]:
        if not isinstance(upload_ids, (list, tuple)) or not upload_ids or not all(isinstance(i, str) and i for i in upload_ids):
            raise InvalidUpload("List the uploads that make up the new version.")
        if len(set(upload_ids)) != len(upload_ids):
            raise InvalidUpload("The same upload is listed twice.")
        if len(upload_ids) > self.MAX_FILES_PER_VERSION:
            raise InvalidUpload(f"A version can have at most {self.MAX_FILES_PER_VERSION} files.")
        if note is not None and (not isinstance(note, str) or len(note) > self.MAX_NOTE):
            raise InvalidUpload(f"The note must be text of at most {self.MAX_NOTE} characters.")
        return list(upload_ids)

    def _assemble(self, upload: UploadRecord, chunks: dict, dataset_id: str, now: datetime) -> NewFile:
        file_id = uuid.uuid4().hex
        key = f"datasets/{dataset_id}/{file_id}"
        whole = hashlib.sha256()

        def blocks():
            for n in range(upload.total_chunks):
                recorded = chunks[n]
                part = hashlib.sha256()
                with self.storage.open(chunk_key(upload.id, n, recorded.sha256)) as handle:
                    while block := handle.read(READ_BLOCK):
                        part.update(block)
                        whole.update(block)
                        yield block
                if part.hexdigest() != recorded.sha256:
                    raise StoredDataChanged()

        written = self.storage.put_stream(key, blocks())
        try:
            if written != upload.declared_size:
                raise StoredDataChanged()
            with self.storage.local_file(key) as path:
                info = inspect_file(path, upload.filename, config=self.loader_config)       # FR-6.8: by content
        except BaseException:
            self.storage.delete(key)
            raise
        return NewFile(file_id, upload.filename, info.kind, written, whole.hexdigest(), key)

    def _restore(self, sessions: list, rejected: set[str]) -> None:
        """After a failed finalise: files that cannot be used are cancelled (quota refunded), the others become open again."""
        with self.database.transaction(write=True) as tx:
            for upload, _ in sessions:
                if upload.id in rejected:
                    self._release(tx, upload, COMPLETING, ABORTED)
                else:
                    self.uploads.transition(tx, upload.id, COMPLETING, OPEN)
        for upload, _ in sessions:
            if upload.id in rejected:
                self.storage.delete_prefix(f"uploads/{upload.id}")
