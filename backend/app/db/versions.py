"""Dataset versions and their files. A version is immutable: a new upload makes a new version, and a version's files never change."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from .connection import IntegrityError, Tx, to_datetime


@dataclass(frozen=True)
class NewFile:
    file_id: str
    filename: str
    kind: str
    size_bytes: int
    sha256: str
    storage_key: str


@dataclass(frozen=True)
class FileRecord:
    id: str
    version_id: str
    filename: str
    kind: str
    size_bytes: int
    sha256: str
    storage_key: str
    created_at: datetime


@dataclass(frozen=True)
class VersionRecord:
    id: str
    dataset_id: str
    number: int
    created_by: str
    created_at: datetime
    note: str
    total_bytes: int
    profile_status: str


def _version(row: dict) -> VersionRecord:
    return VersionRecord(row["id"], row["dataset_id"], int(row["number"]), row["created_by"], to_datetime(row["created_at"]),
                         row["note"], int(row["total_bytes"]), row["profile_status"])


def _file(row: dict) -> FileRecord:
    return FileRecord(row["id"], row["version_id"], row["filename"], row["kind"], int(row["size_bytes"]), row["sha256"],
                      row["storage_key"], to_datetime(row["created_at"]))


class Versions:
    MAX_NUMBER_ATTEMPTS = 25

    def create(self, tx: Tx, *, dataset_id: str, created_by: str, files: list[NewFile], now: datetime, note: str = "",
               version_id: str | None = None) -> tuple[VersionRecord, list[FileRecord]]:
        """Create the next version of a dataset with its files. The number is the highest so far plus one; if two uploads
        finish at once the unique constraint makes one of them take the next number."""
        if not files:
            raise ValueError("a version needs at least one file")
        version_id = version_id or uuid.uuid4().hex
        total = sum(f.size_bytes for f in files)
        for _ in range(self.MAX_NUMBER_ATTEMPTS):
            number = int(tx.scalar("SELECT COALESCE(MAX(number), 0) + 1 FROM dataset_versions WHERE dataset_id = :d", {"d": str(dataset_id)}))
            try:
                with tx.savepoint():
                    tx.execute("INSERT INTO dataset_versions (id, dataset_id, number, created_by, created_at, note, total_bytes) "
                               "VALUES (:id, :d, :number, :by, :now, :note, :total)",
                               {"id": version_id, "d": str(dataset_id), "number": number, "by": str(created_by), "now": now,
                                "note": note, "total": total})
                break
            except IntegrityError:
                if tx.one("SELECT 1 AS x FROM dataset_versions WHERE id = :id", {"id": version_id}):
                    raise                                     # not a number clash: the id itself is repeated
        else:
            raise IntegrityError("could not allocate a version number")
        for f in files:
            tx.execute("INSERT INTO dataset_files (id, version_id, filename, kind, size_bytes, sha256, storage_key, created_at) "
                       "VALUES (:id, :v, :filename, :kind, :size, :sha, :key, :now)",
                       {"id": f.file_id, "v": version_id, "filename": f.filename, "kind": f.kind, "size": f.size_bytes,
                        "sha": f.sha256, "key": f.storage_key, "now": now})
        return self.get(tx, version_id), self.files(tx, version_id)

    def get(self, tx: Tx, version_id: str) -> VersionRecord | None:
        row = tx.one("SELECT * FROM dataset_versions WHERE id = :id", {"id": str(version_id)})
        return None if row is None else _version(row)

    def by_number(self, tx: Tx, dataset_id: str, number: int) -> VersionRecord | None:
        row = tx.one("SELECT * FROM dataset_versions WHERE dataset_id = :d AND number = :n", {"d": str(dataset_id), "n": number})
        return None if row is None else _version(row)

    def list(self, tx: Tx, dataset_id: str) -> list[VersionRecord]:
        """Newest first."""
        return [_version(r) for r in tx.all("SELECT * FROM dataset_versions WHERE dataset_id = :d ORDER BY number DESC", {"d": str(dataset_id)})]

    def files(self, tx: Tx, version_id: str) -> list[FileRecord]:
        return [_file(r) for r in tx.all("SELECT * FROM dataset_files WHERE version_id = :v ORDER BY filename, id", {"v": str(version_id)})]

    def storage_keys(self, tx: Tx, dataset_id: str) -> list[str]:
        """Every stored object of a dataset (for a permanent delete)."""
        rows = tx.all("SELECT f.storage_key FROM dataset_files f JOIN dataset_versions v ON v.id = f.version_id WHERE v.dataset_id = :d",
                      {"d": str(dataset_id)})
        return [r["storage_key"] for r in rows]

    def stored_bytes(self, tx: Tx, dataset_id: str) -> int:
        return int(tx.scalar("SELECT COALESCE(SUM(total_bytes), 0) FROM dataset_versions WHERE dataset_id = :d", {"d": str(dataset_id)}))

    def has_any(self, tx: Tx, dataset_id: str) -> bool:
        return (tx.one("""SELECT 1 FROM dataset_versions WHERE dataset_id = :dataset_id LIMIT 1""", {"dataset_id": str(dataset_id)},) is not None)