"""The audit log (FR-25.5): append-only from the application's point of view (there is no update or delete here)."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from app.accounts import AuditEntry

from .connection import Tx, to_datetime


@dataclass(frozen=True)
class AuditRecord:
    id: str
    created_at: datetime
    actor_id: str | None
    action: str
    target_type: str
    target_id: str | None
    details: dict = field(default_factory=dict)


def add_audit(tx: Tx, entry: AuditEntry, now: datetime) -> str:
    """Store one entry; returns its id."""
    audit_id = uuid.uuid4().hex
    tx.execute(
        "INSERT INTO audit_log (id, created_at, actor_id, action, target_type, target_id, details) "
        "VALUES (:id, :now, :actor, :action, :target_type, :target_id, :details)",
        {"id": audit_id, "now": now, "actor": None if entry.actor_id is None else str(entry.actor_id),
         "action": entry.action, "target_type": entry.target_type,
         "target_id": None if entry.target_id is None else str(entry.target_id),
         "details": json.dumps(entry.details, sort_keys=True, ensure_ascii=False, default=str)})
    return audit_id


def recent_audit(tx: Tx, limit: int = 50, target_type: str | None = None, target_id: str | None = None,
                 actor_id: str | None = None) -> list[AuditRecord]:
    """The newest entries first, optionally only those about one target or made by one actor."""
    where, params = [], {"limit": max(1, min(int(limit), 1000))}
    for column, value in (("target_type", target_type), ("target_id", target_id), ("actor_id", actor_id)):
        if value is not None:
            where.append(f"{column} = :{column}")
            params[column] = str(value)
    rows = tx.all("SELECT * FROM audit_log" + (" WHERE " + " AND ".join(where) if where else "")
                  + " ORDER BY created_at DESC, id DESC LIMIT :limit", params)
    return [AuditRecord(r["id"], to_datetime(r["created_at"]), r["actor_id"], r["action"], r["target_type"],
                        r["target_id"], json.loads(r["details"])) for r in rows]
