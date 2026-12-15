
"""Datasets in the database: creating, sharing, soft delete, and permissions.

* ``access(...)`` builds the ``DatasetAccess`` snapshot that
  ``permissions.authorize`` decides on (a single dataset).

* ``visible(...)`` lists the datasets an actor may see, using
  ``permissions.visible_scope`` translated to SQL. The SQL below is the one
  documented in ``VisibilityScope``; the tests check it against
  ``scope_allows`` and ``can_view`` for every combination.

``owner_disabled`` is not stored: it is derived at query time (owner suspended,
or a temporary account whose expiry has passed), so a dataset becomes Private
the moment its owner is disabled, without waiting for any job (FR-29.4).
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
    """A conflict on a dataset's URL name."""

    status_code, code = 409, "slug_taken"
    message = "You already have a dataset with this URL name."


class InvalidDataset(AccountError):
    """The supplied dataset information is invalid."""

    status_code, code = 422, "invalid_dataset"
    message = "A dataset needs a title, a valid visibility, and valid metadata."


class DatasetNotReady(AccountError):
    """A dataset cannot be published before its first version exists."""

    status_code, code = 409, "dataset_not_ready"
    message = "A dataset must have at least one completed version before publication."


ALLOWED_LICENSES = frozenset(
    {
        "cc0",
        "cc_by_4_0",
        "cc_by_sa_4_0",
        "cc_by_nc_4_0",
        "odbl",
        "mit",
        "other",
        "unknown",
    }
)

ALLOWED_DATA_KINDS = frozenset({"tabular", "text", "image", "geo"})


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

    # Dataset metadata (migration 0005).
    license: str
    license_other: str | None
    long_description_md: str
    source_url: str | None
    category_id: str | None
    data_kind: str | None
    cover_image_key: str | None
    personal_data_legal_basis_confirmed: bool
    personal_data_confirmation_at: datetime | None


_COLUMNS = """
    d.id,
    d.owner_id,
    d.slug,
    d.title,
    d.description,
    d.visibility,
    d.hidden,
    d.created_at,
    d.updated_at,
    d.deleted_at,
    d.license,
    d.license_other,
    d.long_description_md,
    d.source_url,
    d.category_id,
    d.data_kind,
    d.cover_image_key,
    d.personal_data_legal_basis_confirmed,
    d.personal_data_confirmation_at
"""


def _record(row: dict) -> DatasetRecord:
    """Convert a database row into the application dataset model."""
    return DatasetRecord(
        id=row["id"],
        owner_id=row["owner_id"],
        slug=row["slug"],
        title=row["title"],
        description=row["description"],
        visibility=Visibility(row["visibility"]),
        hidden=bool(row["hidden"]),
        created_at=to_datetime(row["created_at"]),
        updated_at=to_datetime(row["updated_at"]),
        deleted_at=to_datetime(row["deleted_at"]),
        license=row["license"],
        license_other=row["license_other"],
        long_description_md=row["long_description_md"],
        source_url=row["source_url"],
        category_id=row["category_id"],
        data_kind=row["data_kind"],
        cover_image_key=row["cover_image_key"],
        personal_data_legal_basis_confirmed=bool(
            row["personal_data_legal_basis_confirmed"]
        ),
        personal_data_confirmation_at=to_datetime(
            row["personal_data_confirmation_at"]
        ),
    )


# ======================================================================================
# The visibility scope as SQL
# ======================================================================================

# ``d`` is the dataset and ``o`` its owner. Written exactly as in
# VisibilityScope's documentation, with the owner-disabled test spelled out:
# the owner is suspended, or is a temporary account whose expiry is not in the future.

_OWNER_DISABLED = (
    "(o.suspended OR (o.account_type = 'temporary' AND o.expires_at <= :now))"
)

SCOPE_SQL = f"""
d.deleted_at IS NULL AND (
       :everything
    OR d.owner_id = :user_id
    OR ( NOT d.hidden AND (
              EXISTS (
                  SELECT 1
                  FROM dataset_shares s
                  WHERE s.dataset_id = d.id AND s.user_id = :user_id
              )
           OR ( NOT {_OWNER_DISABLED}
                AND (
                    d.visibility = 'public'
                    OR (d.visibility = 'domain' AND :see_domain)
                )
              )
        )
    )
)
"""


def scope_parameters(scope: VisibilityScope, now: datetime) -> dict:
    return {
        "everything": bool(scope.everything),
        "user_id": None if scope.user_id is None else str(scope.user_id),
        "see_domain": Visibility.DOMAIN in scope.visibilities,
        "now": now,
    }


class Datasets:
    """Queries about datasets. Every method takes the transaction it should run in."""

    MAX_SLUG_ATTEMPTS = 200

    # ---------------------------------------------------------------- reading

    def get(self, tx: Tx, dataset_id: str) -> DatasetRecord | None:
        row = tx.one(
            f"SELECT {_COLUMNS} FROM datasets d WHERE d.id = :id",
            {"id": str(dataset_id)},
        )
        return None if row is None else _record(row)

    def by_owner_slug(
        self, tx: Tx, owner_id: str, slug: str
    ) -> DatasetRecord | None:
        """The live dataset an owner has under this URL name (a deleted one does not count)."""
        row = tx.one(
            f"SELECT {_COLUMNS} FROM datasets d "
            "WHERE d.owner_id = :owner "
            "AND lower(d.slug) = :slug "
            "AND d.deleted_at IS NULL",
            {"owner": str(owner_id), "slug": slug.strip().lower()},
        )
        return None if row is None else _record(row)

    def shared_with(self, tx: Tx, dataset_id: str) -> frozenset[str]:
        rows = tx.all(
            "SELECT user_id FROM dataset_shares WHERE dataset_id = :id",
            {"id": str(dataset_id)},
        )
        return frozenset(row["user_id"] for row in rows)


    def category_exists(self, tx: Tx, category_id: str) -> bool:
        """Return whether a dataset category exists."""
        return (
            tx.one(
                "SELECT id FROM categories WHERE id = :id",
                {"id": category_id},
            )
            is not None
        )

    def add_tags(
        self,
        tx: Tx,
        dataset_id: str,
        tags: list[str],
        now: datetime,
    ) -> list[str]:
        """Create missing global tags and associate them with a dataset."""
        if len(tags) > 10:
            raise InvalidDataset()

        normalized: list[str] = []

        for value in tags:
            if not isinstance(value, str):
                raise InvalidDataset()

            tag = value.strip().lower()

            if not 1 <= len(tag) <= 30:
                raise InvalidDataset()

            if tag not in normalized:
                normalized.append(tag)

        for tag in normalized:
            tx.execute(
                """
                INSERT INTO tags (name)
                VALUES (:name)
                ON CONFLICT (name) DO NOTHING
                """,
                {"name": tag},
            )

            tx.execute(
                """
                INSERT INTO dataset_tags (
                    dataset_id,
                    tag_name,
                    created_at
                )
                VALUES (
                    :dataset_id,
                    :tag_name,
                    :now
                )
                """,
                {
                    "dataset_id": str(dataset_id),
                    "tag_name": tag,
                    "now": now,
                },
            )

        return normalized

    def tags_for(self, tx: Tx, dataset_id: str) -> list[str]:
        """Return the tags associated with a dataset."""
        rows = tx.all(
            """
            SELECT tag_name
            FROM dataset_tags
            WHERE dataset_id = :dataset_id
            ORDER BY tag_name
            """,
            {"dataset_id": str(dataset_id)},
        )

        return [row["tag_name"] for row in rows]

    def access(
        self, tx: Tx, dataset_id: str, now: datetime
    ) -> DatasetAccess | None:
        """The snapshot ``permissions.authorize`` decides on, or None if absent."""
        row = tx.one(
            f"SELECT {_COLUMNS}, "
            "o.suspended AS owner_suspended, "
            "o.account_type AS owner_type, "
            "o.expires_at AS owner_expires "
            "FROM datasets d "
            "JOIN users o ON o.id = d.owner_id "
            "WHERE d.id = :id",
            {"id": str(dataset_id)},
        )
        if row is None:
            return None

        expires = to_datetime(row["owner_expires"])
        owner_disabled = bool(row["owner_suspended"]) or (
            row["owner_type"] == "temporary"
            and expires is not None
            and expires <= now
        )

        return DatasetAccess(
            owner_id=row["owner_id"],
            visibility=Visibility(row["visibility"]),
            shared_with=self.shared_with(tx, dataset_id),
            deleted=row["deleted_at"] is not None,
            hidden=bool(row["hidden"]),
            owner_disabled=owner_disabled,
            dataset_id=row["id"],
        )

    # ---------------------------------------------------------------- listing (FR-2.4)

    def visible(
        self,
        tx: Tx,
        actor: Actor,
        now: datetime,
        limit: int = 50,
        offset: int = 0,
    ) -> list[DatasetRecord]:
        """The datasets ``actor`` may see, most recently updated first."""
        params = scope_parameters(visible_scope(actor, now), now)
        params.update(
            limit=max(1, min(int(limit), 500)),
            offset=max(0, int(offset)),
        )

        rows = tx.all(
            f"SELECT {_COLUMNS} "
            "FROM datasets d "
            "JOIN users o ON o.id = d.owner_id "
            f"WHERE {SCOPE_SQL} "
            "ORDER BY d.updated_at DESC, d.id "
            "LIMIT :limit OFFSET :offset",
            params,
        )
        return [_record(row) for row in rows]

    def count_visible(self, tx: Tx, actor: Actor, now: datetime) -> int:
        params = scope_parameters(visible_scope(actor, now), now)
        return int(
            tx.scalar(
                "SELECT count(*) "
                "FROM datasets d "
                "JOIN users o ON o.id = d.owner_id "
                f"WHERE {SCOPE_SQL}",
                params,
            )
        )

    # ---------------------------------------------------------------- creating

    def create(
        self,
        tx: Tx,
        *,
        owner_id: str,
        title: str,
        visibility: Visibility | str,
        now: datetime,
        slug: str | None = None,
        description: str = "",
        dataset_id: str | None = None,
        license: str = "unknown",
        license_other: str | None = None,
        long_description_md: str = "",
        source_url: str | None = None,
        category_id: str | None = None,
        data_kind: str | None = None,
        cover_image_key: str | None = None,
        personal_data_legal_basis_confirmed: bool = False,
    ) -> DatasetRecord:
        """Create a dataset, including its initial metadata.

        If no slug is supplied, one is generated from the title
        (``my-data``, then ``my-data-2`` if taken).

        The legal-basis confirmation timestamp is generated here using ``now``.
        It is not accepted from the caller.
        """
        title = title.strip()

        try:
            visibility = Visibility(visibility)
        except (TypeError, ValueError):
            raise InvalidDataset() from None

        if not title:
            raise InvalidDataset()

        # Validate and normalize the license.
        if not isinstance(license, str):
            raise InvalidDataset()

        license = license.strip().lower()
        if license not in ALLOWED_LICENSES:
            raise InvalidDataset()

        if license == "other":
            if not isinstance(license_other, str) or not license_other.strip():
                raise InvalidDataset()
            license_other = license_other.strip()
        elif license_other is not None:
            raise InvalidDataset()

        # Validate the optional data kind.
        if data_kind is not None:
            if not isinstance(data_kind, str):
                raise InvalidDataset()

            data_kind = data_kind.strip().lower()
            if data_kind not in ALLOWED_DATA_KINDS:
                raise InvalidDataset()

        # Normalize optional text/key fields without changing long Markdown.
        if source_url is not None:
            source_url = source_url.strip() or None

        if category_id is not None:
            category_id = category_id.strip() or None

        if cover_image_key is not None:
            cover_image_key = cover_image_key.strip() or None

        confirmed = bool(personal_data_legal_basis_confirmed)
        confirmation_at = now if confirmed else None

        values = {
            "id": dataset_id or uuid.uuid4().hex,
            "owner_id": str(owner_id),
            "title": title,
            "description": description,
            "visibility": visibility,
            "created_at": now,
            "updated_at": now,
            "license": license,
            "license_other": license_other,
            "long_description_md": long_description_md,
            "source_url": source_url,
            "category_id": category_id,
            "data_kind": data_kind,
            "cover_image_key": cover_image_key,
            "personal_data_legal_basis_confirmed": confirmed,
            "personal_data_confirmation_at": confirmation_at,
        }

        def insert(candidate: str) -> None:
            tx.execute(
                """
                INSERT INTO datasets (
                    id,
                    owner_id,
                    slug,
                    title,
                    description,
                    visibility,
                    created_at,
                    updated_at,
                    license,
                    license_other,
                    long_description_md,
                    source_url,
                    category_id,
                    data_kind,
                    cover_image_key,
                    personal_data_legal_basis_confirmed,
                    personal_data_confirmation_at
                )
                VALUES (
                    :id,
                    :owner_id,
                    :slug,
                    :title,
                    :description,
                    :visibility,
                    :created_at,
                    :updated_at,
                    :license,
                    :license_other,
                    :long_description_md,
                    :source_url,
                    :category_id,
                    :data_kind,
                    :cover_image_key,
                    :personal_data_legal_basis_confirmed,
                    :personal_data_confirmation_at
                )
                """,
                {**values, "slug": candidate},
            )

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
        """Mark a dataset as changed: lists show the most recently changed first."""
        tx.execute(
            "UPDATE datasets SET updated_at = :now WHERE id = :id",
            {"now": now, "id": str(dataset_id)},
        )

    def set_visibility(
        self,
        tx: Tx,
        dataset_id: str,
        visibility: Visibility | str,
        now: datetime,
    ) -> bool:
        changed = tx.execute(
            "UPDATE datasets "
            "SET visibility = :v, updated_at = :now "
            "WHERE id = :id",
            {
                "v": Visibility(visibility),
                "now": now,
                "id": str(dataset_id),
            },
        )
        return changed == 1

    def set_hidden(
        self, tx: Tx, dataset_id: str, hidden: bool, now: datetime
    ) -> bool:
        """A moderator hides or unhides a dataset (F25)."""
        return (
            tx.execute(
                "UPDATE datasets "
                "SET hidden = :h, updated_at = :now "
                "WHERE id = :id",
                {"h": hidden, "now": now, "id": str(dataset_id)},
            )
            == 1
        )

    def soft_delete(self, tx: Tx, dataset_id: str, now: datetime) -> bool:
        return (
            tx.execute(
                "UPDATE datasets "
                "SET deleted_at = :now, updated_at = :now "
                "WHERE id = :id AND deleted_at IS NULL",
                {"now": now, "id": str(dataset_id)},
            )
            == 1
        )

    def restore(self, tx: Tx, dataset_id: str, now: datetime) -> bool:
        """Undo a soft delete; raises SlugTaken if the URL name is now in use."""
        row = self.get(tx, dataset_id)
        if row is None or row.deleted_at is None:
            return False

        if self.by_owner_slug(tx, row.owner_id, row.slug):
            raise SlugTaken()

        return (
            tx.execute(
                "UPDATE datasets "
                "SET deleted_at = NULL, updated_at = :now "
                "WHERE id = :id",
                {"now": now, "id": str(dataset_id)},
            )
            == 1
        )

    def share(
        self, tx: Tx, dataset_id: str, user_id: str, now: datetime
    ) -> bool:
        """Share with a user; False if already shared or if the user owns it."""
        dataset = self.get(tx, dataset_id)
        if dataset is None or str(user_id) == dataset.owner_id:
            return False

        if str(user_id) in self.shared_with(tx, dataset_id):
            return False

        tx.execute(
            "INSERT INTO dataset_shares (dataset_id, user_id, created_at) "
            "VALUES (:d, :u, :now)",
            {"d": str(dataset_id), "u": str(user_id), "now": now},
        )
        return True

    def unshare(self, tx: Tx, dataset_id: str, user_id: str) -> bool:
        return (
            tx.execute(
                "DELETE FROM dataset_shares "
                "WHERE dataset_id = :d AND user_id = :u",
                {"d": str(dataset_id), "u": str(user_id)},
            )
            == 1
        )


    def list_categories(self, tx: Tx) -> list[dict]:
        """Return all available dataset categories in display order."""
        return tx.all(
            """
            SELECT id, name, sort_order
            FROM categories
            ORDER BY sort_order, lower(name), id
            """
        )

    def suggest_tags(
        self,
        tx: Tx,
        prefix: str = "",
        limit: int = 10,
    ) -> list[str]:
        """Return existing tags matching a normalized prefix."""
        normalized_prefix = prefix.strip().lower()
        safe_limit = max(1, min(int(limit), 50))

        rows = tx.all(
            """
            SELECT name
            FROM tags
            WHERE substr(name, 1, :prefix_length) = :prefix
            ORDER BY name
            LIMIT :limit
            """,
            {
                "prefix_length": len(normalized_prefix),
                "prefix": normalized_prefix,
                "limit": safe_limit,
            },
        )

        return [row["name"] for row in rows]