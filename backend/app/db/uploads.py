"""Upload sessions and their chunks. A session reserves the file's size from the owner's quota (the caller does that, in the same
transaction); the statuses are open, completing (a finalise is running), completed, aborted and expired."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from .connection import IntegrityError, Tx, to_datetime

OPEN, COMPLETING, COMPLETED, ABORTED, EXPIRED = "open", "completing", "completed", "aborted", "expired"
STUCK_COMPLETING_AFTER = timedelta(hours=1)           # a finalise that has not finished an hour after expiry is considered dead


@dataclass(frozen=True)
class UploadRecord:
    id: str
    dataset_id: str
    owner_id: str
    filename: str
    kind: str
    declared_size: int
    chunk_size: int
    total_chunks: int
    status: str
    created_at: datetime
    expires_at: datetime
    version_id: str | None

    def chunk_length(self, n: int) -> int:
        """The exact size chunk `n` must have: `chunk_size`, except the last one, which is what is left."""
        return self.declared_size - (self.total_chunks - 1) * self.chunk_size if n == self.total_chunks - 1 else self.chunk_size


@dataclass(frozen=True)
class ChunkRecord:
    n: int
    size_bytes: int
    sha256: str


def _record(row: dict) -> UploadRecord:
    return UploadRecord(
        id=row["id"], dataset_id=row["dataset_id"], owner_id=row["owner_id"], filename=row["filename"], kind=row["kind"],
        declared_size=int(row["declared_size"]), chunk_size=int(row["chunk_size"]), total_chunks=int(row["total_chunks"]),
        status=row["status"], created_at=to_datetime(row["created_at"]), expires_at=to_datetime(row["expires_at"]),
        version_id=row["version_id"])


def total_chunks_for(size: int, chunk_size: int) -> int:
    return max(1, -(-size // chunk_size))              # ceiling division


class Uploads:
    def create(self, tx: Tx, *, dataset_id: str, owner_id: str, filename: str, kind: str, size: int, chunk_size: int,
               now: datetime, expires_at: datetime, upload_id: str | None = None) -> UploadRecord:
        upload_id = upload_id or uuid.uuid4().hex
        tx.execute(
            "INSERT INTO uploads (id, dataset_id, owner_id, filename, kind, declared_size, chunk_size, total_chunks, status, "
            "created_at, expires_at) VALUES (:id, :dataset, :owner, :filename, :kind, :size, :chunk, :total, 'open', :now, :expires)",
            {"id": upload_id, "dataset": str(dataset_id), "owner": str(owner_id), "filename": filename, "kind": kind, "size": size,
             "chunk": chunk_size, "total": total_chunks_for(size, chunk_size), "now": now, "expires": expires_at})
        return self.get(tx, upload_id)

    def get(self, tx: Tx, upload_id: str) -> UploadRecord | None:
        row = tx.one("SELECT * FROM uploads WHERE id = :id", {"id": str(upload_id)})
        return None if row is None else _record(row)

    def count_open(self, tx: Tx, owner_id: str, now: datetime) -> int:
        """Sessions of this owner that still hold quota: open and not yet past their expiry, or being finalised."""
        return int(tx.scalar("SELECT count(*) FROM uploads WHERE owner_id = :owner AND "
                             "((status = 'open' AND expires_at > :now) OR status = 'completing')",
                             {"owner": str(owner_id), "now": now}))

    # ---------------------------------------------------------------- chunks
    def add_chunk(self, tx: Tx, upload_id: str, n: int, size: int, sha256: str, now: datetime) -> None:
        """Record that chunk `n` is stored. Sending the same chunk again replaces the record (a retry is harmless)."""
        values = {"u": str(upload_id), "n": n, "size": size, "sha": sha256, "now": now}
        try:
            with tx.savepoint():
                tx.execute("INSERT INTO upload_chunks (upload_id, n, size_bytes, sha256, created_at) VALUES (:u, :n, :size, :sha, :now)", values)
        except IntegrityError:
            tx.execute("UPDATE upload_chunks SET size_bytes = :size, sha256 = :sha, created_at = :now WHERE upload_id = :u AND n = :n", values)

    def chunks(self, tx: Tx, upload_id: str) -> dict[int, ChunkRecord]:
        rows = tx.all("SELECT n, size_bytes, sha256 FROM upload_chunks WHERE upload_id = :u ORDER BY n", {"u": str(upload_id)})
        return {int(r["n"]): ChunkRecord(int(r["n"]), int(r["size_bytes"]), r["sha256"]) for r in rows}

    # ---------------------------------------------------------------- status changes (each is atomic: it only happens from the expected status)
    def transition(self, tx: Tx, upload_id: str, from_status: str, to_status: str, version_id: str | None = None) -> bool:
        """Move a session from one status to another; False if it was not in `from_status` (someone else got there first)."""
        return tx.execute("UPDATE uploads SET status = :to, version_id = COALESCE(:version, version_id) WHERE id = :id AND status = :from",
                          {"to": to_status, "from": from_status, "id": str(upload_id), "version": version_id}) == 1

    def stale(self, tx: Tx, now: datetime, limit: int = 100) -> list[UploadRecord]:
        """Sessions that should be cleaned up: open ones past their expiry, and finalises that never finished."""
        rows = tx.all("SELECT * FROM uploads WHERE (status = 'open' AND expires_at <= :now) OR (status = 'completing' AND expires_at <= :stuck) "
                      "ORDER BY expires_at LIMIT :limit", {"now": now, "stuck": now - STUCK_COMPLETING_AFTER, "limit": limit})
        return [_record(r) for r in rows]
