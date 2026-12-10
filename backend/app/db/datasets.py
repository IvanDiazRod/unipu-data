"""Datasets in the database: creating, sharing, soft delete, and the two ways permissions meet SQL.

* `access(...)` builds the `DatasetAccess` snapshot that `permissions.authorize` decides on (a single dataset).
* `visible(...)` lists the datasets an actor may see, using `permissions.visible_scope` translated to SQL. The SQL below is
  the one documented in `VisibilityScope`; the tests check it against `scope_allows` and `can_view` for every combination.

`owner_disabled` is not stored: it is derived at query time (owner suspended, or a temporary account whose expiry has
passed), so a dataset becomes Private the moment its owner is disabled, without waiting for any job (FR-29.4).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from app.accounts import AccountError
from app.accounts.handles import slugify
from app.permissions import Actor, DatasetAccess, Visibility, visible_scope
from app.permissions.policy import VisibilityScope

from .connection import IntegrityError, Tx, to_datetime


class SlugTaken(AccountError):
    """A conflict on a dataset's URL name. (Shares the base class of the other 409/422 domain errors.)"""

    status_code, code = 409, "slug_taken"
    message = "You already have a dataset with this URL name."


class InvalidDataset(AccountError):
    status_code, code = 422, "invalid_dataset"
    message = "A dataset needs a title and a valid visibility."


@dataclass(frozen=True)
class DatasetRecord:
    id: str
    owner_id: str
    slug: str
    title: str
    description: str
    visibility: Visibility
    hidden: bool
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None


_COLUMNS = "d.id, d.owner_id, d.slug, d.title, d.description, d.visibility, d.hidden, d.created_at, d.updated_at, d.deleted_at"


def _record(row: dict) -> DatasetRecord:
    return DatasetRecord(
        id=row["id"], owner_id=row["owner_id"], slug=row["slug"], title=row["title"], description=row["description"],
        visibility=Visibility(row["visibility"]), hidden=bool(row["hidden"]), created_at=to_datetime(row["created_at"]),
        updated_at=to_datetime(row["updated_at"]), deleted_at=to_datetime(row["deleted_at"]))


# ======================================================================================
# The visibility scope as SQL
# ======================================================================================

# `d` is the dataset and `o` its owner. Written exactly as in VisibilityScope's documentation, with the owner-disabled
# test spelled out: the owner is suspended, or is a temporary account whose expiry is not in the future.
_OWNER_DISABLED = "(o.suspended OR (o.account_type = 'temporary' AND o.expires_at <= :now))"
SCOPE_SQL = f"""
d.deleted_at IS NULL AND (
       :everything
    OR d.owner_id = :user_id
    OR ( NOT d.hidden AND (
              EXISTS (SELECT 1 FROM dataset_shares s WHERE s.dataset_id = d.id AND s.user_id = :user_id)
           OR ( NOT {_OWNER_DISABLED}
                AND ( d.visibility = 'public' OR ( d.visibility = 'domain' AND :see_domain ) ) ) ) )
)"""


def scope_parameters(scope: VisibilityScope, now: datetime) -> dict:
    return {"everything": bool(scope.everything), "user_id": None if scope.user_id is None else str(scope.user_id),
            "see_domain": Visibility.DOMAIN in scope.visibilities, "now": now}


class Datasets:
    """Queries about datasets. Every method takes the transaction it should run in."""

    MAX_SLUG_ATTEMPTS = 200

    # ---------------------------------------------------------------- reading
    def get(self, tx: Tx, dataset_id: str) -> DatasetRecord | None:
        row = tx.one(f"SELECT {_COLUMNS} FROM datasets d WHERE d.id = :id", {"id": str(dataset_id)})
        return None if row is None else _record(row)

    def by_owner_slug(self, tx: Tx, owner_id: str, slug: str) -> DatasetRecord | None:
        """The live dataset an owner has under this URL name (a deleted one does not count)."""
        row = tx.one(f"SELECT {_COLUMNS} FROM datasets d "
                     "WHERE d.owner_id = :owner AND lower(d.slug) = :slug AND d.deleted_at IS NULL",
                     {"owner": str(owner_id), "slug": slug.strip().lower()})
        return None if row is None else _record(row)

    def shared_with(self, tx: Tx, dataset_id: str) -> frozenset[str]:
        rows = tx.all("SELECT user_id FROM dataset_shares WHERE dataset_id = :id", {"id": str(dataset_id)})
        return frozenset(r["user_id"] for r in rows)

    def access(self, tx: Tx, dataset_id: str, now: datetime) -> DatasetAccess | None:
        """The snapshot `permissions.authorize` decides on, or None if there is no such dataset."""
        row = tx.one(
            f"SELECT {_COLUMNS}, o.suspended AS owner_suspended, o.account_type AS owner_type, o.expires_at AS owner_expires "
            "FROM datasets d JOIN users o ON o.id = d.owner_id WHERE d.id = :id", {"id": str(dataset_id)})
        if row is None:
            return None
        expires = to_datetime(row["owner_expires"])
        owner_disabled = bool(row["owner_suspended"]) or (row["owner_type"] == "temporary" and expires is not None
                                                          and expires <= now)
        return DatasetAccess(
            owner_id=row["owner_id"], visibility=Visibility(row["visibility"]),
            shared_with=self.shared_with(tx, dataset_id), deleted=row["deleted_at"] is not None,
            hidden=bool(row["hidden"]), owner_disabled=owner_disabled, dataset_id=row["id"])

    # ---------------------------------------------------------------- listing (FR-2.4)
    def visible(self, tx: Tx, actor: Actor, now: datetime, limit: int = 50, offset: int = 0) -> list[DatasetRecord]:
        """The datasets `actor` may see, most recently updated first. Same rules as `authorize(..., VIEW)`."""
        params = scope_parameters(visible_scope(actor, now), now)
        params.update(limit=max(1, min(int(limit), 500)), offset=max(0, int(offset)))
        rows = tx.all(f"SELECT {_COLUMNS} FROM datasets d JOIN users o ON o.id = d.owner_id WHERE {SCOPE_SQL} "
                      "ORDER BY d.updated_at DESC, d.id LIMIT :limit OFFSET :offset", params)
        return [_record(r) for r in rows]

    def count_visible(self, tx: Tx, actor: Actor, now: datetime) -> int:
        params = scope_parameters(visible_scope(actor, now), now)
        return int(tx.scalar(f"SELECT count(*) FROM datasets d JOIN users o ON o.id = d.owner_id WHERE {SCOPE_SQL}", params))

    # ---------------------------------------------------------------- creating
    def create(self, tx: Tx, *, owner_id: str, title: str, visibility: Visibility | str, now: datetime,
               slug: str | None = None, description: str = "", dataset_id: str | None = None) -> DatasetRecord:
        """Create a dataset. Without a `slug` one is made from the title (`my-data`, then `my-data-2` if taken)."""
        title = title.strip()
        try:
            visibility = Visibility(visibility)
        except ValueError:
            raise InvalidDataset() from None
        if not title:
            raise InvalidDataset()
        values = {"id": dataset_id or uuid.uuid4().hex, "owner_id": str(owner_id), "title": title,
                  "description": description, "visibility": visibility, "created_at": now, "updated_at": now}

        def insert(candidate: str) -> None:
            tx.execute("INSERT INTO datasets (id, owner_id, slug, title, description, visibility, created_at, updated_at) "
                       "VALUES (:id, :owner_id, :slug, :title, :description, :visibility, :created_at, :updated_at)",
                       {**values, "slug": candidate})

        if slug is not None:
            slug = slug.strip().lower()
            if self.by_owner_slug(tx, owner_id, slug):
                raise SlugTaken()
            try:
                with tx.savepoint():
                    insert(slug)
            except IntegrityError:
                if self.by_owner_slug(tx, owner_id, slug):
                    raise SlugTaken() from None
                raise
        else:
            base = slugify(title, 90) or "dataset"
            for number in range(1, self.MAX_SLUG_ATTEMPTS + 1):
                candidate = base if number == 1 else f"{base}-{number}"
                if self.by_owner_slug(tx, owner_id, candidate):
                    continue
                try:
                    with tx.savepoint():
                        insert(candidate)
                    break
                except IntegrityError:
                    if self.by_owner_slug(tx, owner_id, candidate):
                        continue
                    raise
            else:
                raise SlugTaken()
        return self.get(tx, values["id"])

    # ---------------------------------------------------------------- changing
    def touch(self, tx: Tx, dataset_id: str, now: datetime) -> None:
        """Mark a dataset as changed (a new version, new metadata): lists show the most recently changed first."""
        tx.execute("UPDATE datasets SET updated_at = :now WHERE id = :id", {"now": now, "id": str(dataset_id)})

    def set_visibility(self, tx: Tx, dataset_id: str, visibility: Visibility | str, now: datetime) -> bool:
        changed = tx.execute("UPDATE datasets SET visibility = :v, updated_at = :now WHERE id = :id",
                             {"v": Visibility(visibility), "now": now, "id": str(dataset_id)})
        return changed == 1

    def set_hidden(self, tx: Tx, dataset_id: str, hidden: bool, now: datetime) -> bool:
        """A moderator hides or unhides a dataset (F25)."""
        return tx.execute("UPDATE datasets SET hidden = :h, updated_at = :now WHERE id = :id",
                          {"h": hidden, "now": now, "id": str(dataset_id)}) == 1

    def soft_delete(self, tx: Tx, dataset_id: str, now: datetime) -> bool:
        return tx.execute("UPDATE datasets SET deleted_at = :now, updated_at = :now WHERE id = :id AND deleted_at IS NULL",
                          {"now": now, "id": str(dataset_id)}) == 1

    def restore(self, tx: Tx, dataset_id: str, now: datetime) -> bool:
        """Undo a soft delete. Raises SlugTaken if the owner has meanwhile used the same URL name."""
        row = self.get(tx, dataset_id)
        if row is None or row.deleted_at is None:
            return False
        if self.by_owner_slug(tx, row.owner_id, row.slug):
            raise SlugTaken()
        return tx.execute("UPDATE datasets SET deleted_at = NULL, updated_at = :now WHERE id = :id",
                          {"now": now, "id": str(dataset_id)}) == 1

    def share(self, tx: Tx, dataset_id: str, user_id: str, now: datetime) -> bool:
        """Share with a user; False if it was already shared. Sharing with the owner is meaningless and refused."""
        dataset = self.get(tx, dataset_id)
        if dataset is None or str(user_id) == dataset.owner_id:
            return False
        if str(user_id) in self.shared_with(tx, dataset_id):
            return False
        tx.execute("INSERT INTO dataset_shares (dataset_id, user_id, created_at) VALUES (:d, :u, :now)",
                   {"d": str(dataset_id), "u": str(user_id), "now": now})
        return True

    def unshare(self, tx: Tx, dataset_id: str, user_id: str) -> bool:
        return tx.execute("DELETE FROM dataset_shares WHERE dataset_id = :d AND user_id = :u",
                          {"d": str(dataset_id), "u": str(user_id)}) == 1
