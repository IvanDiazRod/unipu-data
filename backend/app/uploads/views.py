"""What the API tells the browser about versions, files and upload sessions. Nothing internal: no storage keys, no other users' ids."""
from __future__ import annotations

from app.db.versions import FileRecord, VersionRecord


def file_json(file: FileRecord) -> dict:
    return {"id": file.id, "filename": file.filename, "kind": file.kind, "size_bytes": file.size_bytes, "sha256": file.sha256,
            "created_at": file.created_at.isoformat()}


def version_json(version: VersionRecord, files: list[FileRecord] | None = None) -> dict:
    shown = {"id": version.id, "dataset_id": version.dataset_id, "number": version.number, "created_at": version.created_at.isoformat(),
             "note": version.note, "total_bytes": version.total_bytes, "profile_status": version.profile_status}
    if files is not None:
        shown["files"] = [file_json(f) for f in files]
    return shown
