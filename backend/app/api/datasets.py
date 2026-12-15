
"""Dataset catalogue, creation, metadata and visibility endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator

from app.api.deps import current_user, optional_actor
from app.auth.service import Authenticated
from app.db import Database
from app.db.datasets import (
    DatasetNotReady,
    DatasetRecord,
    Datasets,
    InvalidDataset,
)
from app.db.versions import Versions
from app.permissions import (
    Action,
    Actor,
    Visibility,
    dataset_not_found,
    require,
)


DatasetLicense = Literal[
    "cc0",
    "cc_by_4_0",
    "cc_by_sa_4_0",
    "cc_by_nc_4_0",
    "odbl",
    "mit",
    "other",
    "unknown",
]


# ======================================================================================
# Request models
# ======================================================================================


class DatasetCreateRequest(BaseModel):
    """Metadata required to create a dataset."""

    title: str = Field(min_length=5, max_length=120)
    description: str = Field(default="", max_length=300)
    long_description_md: str = Field(default="", max_length=20_000)

    license: DatasetLicense
    license_other: str | None = None

    source_url: str | None = Field(default=None, max_length=2048)
    category_id: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=10)

    visibility: Visibility = Field(
        default=Visibility.PRIVATE,
        description=(
            "Requested final visibility. New datasets are always created "
            "as private until their first version is finalized."
        ),
    )

    personal_data_legal_basis_confirmed: bool = Field(strict=True)

    @field_validator("title", mode="before")
    @classmethod
    def normalize_title(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("description", mode="before")
    @classmethod
    def normalize_description(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("license", mode="before")
    @classmethod
    def normalize_license(cls, value):
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("license_other", mode="before")
    @classmethod
    def normalize_license_other(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value):
        if value is None:
            return None

        value = value.strip()

        if not value:
            return None

        try:
            parsed = urlsplit(value)
        except ValueError:
            raise ValueError("Invalid source URL.") from None

        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
        ):
            raise ValueError("Source URL must be an HTTP or HTTPS URL.")

        return value

    @field_validator("category_id", mode="before")
    @classmethod
    def normalize_category_id(cls, value):
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value):
        if not isinstance(value, list):
            return value

        normalized = []

        for item in value:
            if not isinstance(item, str):
                raise ValueError("Every tag must be a string.")

            tag = item.strip().lower()

            if not 1 <= len(tag) <= 30:
                raise ValueError(
                    "Tags must contain between 1 and 30 characters."
                )

            if tag in normalized:
                raise ValueError("Duplicate tags are not allowed.")

            normalized.append(tag)

        return normalized

    @field_validator("personal_data_legal_basis_confirmed")
    @classmethod
    def require_legal_basis_confirmation(cls, value):
        if value is not True:
            raise ValueError(
                "You must confirm that you have a legal basis "
                "for any personal data."
            )
        return value


class DatasetVisibilityRequest(BaseModel):
    """Requested visibility after the first version has been created."""

    visibility: Visibility


# ======================================================================================
# Response models
# ======================================================================================


class DatasetListItem(BaseModel):
    """Public API representation of a dataset in the catalogue."""

    id: str
    owner_id: str
    slug: str
    title: str
    description: str
    visibility: Visibility
    hidden: bool
    created_at: datetime
    updated_at: datetime


class DatasetListResponse(BaseModel):
    """Paginated dataset catalogue response."""

    items: list[DatasetListItem]
    page: int
    per_page: int
    total: int


class DatasetCreatedResponse(BaseModel):
    """API representation returned after creating a dataset."""

    id: str
    owner_id: str
    slug: str
    title: str
    description: str
    visibility: Visibility
    hidden: bool
    created_at: datetime
    updated_at: datetime

    license: str
    license_other: str | None
    long_description_md: str
    source_url: str | None
    category_id: str | None
    data_kind: str | None
    cover_image_key: str | None

    tags: list[str]


class DatasetCategoryItem(BaseModel):
    """A category available for dataset classification."""

    id: str
    name: str
    sort_order: int


class DatasetCategoryListResponse(BaseModel):
    """Available dataset categories."""

    items: list[DatasetCategoryItem]


class DatasetTagListResponse(BaseModel):
    """Tag suggestions for autocomplete."""

    items: list[str]


# ======================================================================================
# Serializers
# ======================================================================================


def dataset_json(dataset: DatasetRecord) -> DatasetListItem:
    """Convert an internal dataset record into its catalogue representation."""

    return DatasetListItem(
        id=dataset.id,
        owner_id=dataset.owner_id,
        slug=dataset.slug,
        title=dataset.title,
        description=dataset.description,
        visibility=dataset.visibility,
        hidden=dataset.hidden,
        created_at=dataset.created_at,
        updated_at=dataset.updated_at,
    )


def dataset_created_json(
    dataset: DatasetRecord,
    tags: list[str],
) -> DatasetCreatedResponse:
    """Convert a newly created dataset into its API representation."""

    return DatasetCreatedResponse(
        id=dataset.id,
        owner_id=dataset.owner_id,
        slug=dataset.slug,
        title=dataset.title,
        description=dataset.description,
        visibility=dataset.visibility,
        hidden=dataset.hidden,
        created_at=dataset.created_at,
        updated_at=dataset.updated_at,
        license=dataset.license,
        license_other=dataset.license_other,
        long_description_md=dataset.long_description_md,
        source_url=dataset.source_url,
        category_id=dataset.category_id,
        data_kind=dataset.data_kind,
        cover_image_key=dataset.cover_image_key,
        tags=tags,
    )


# ======================================================================================
# Router
# ======================================================================================


def build_datasets_router(database: Database) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["datasets"])

    repository = Datasets()
    versions = Versions()

    # ---------------------------------------------------------------- categories

    @router.get(
        "/categories",
        response_model=DatasetCategoryListResponse,
        summary="List available dataset categories",
    )
    def list_categories() -> DatasetCategoryListResponse:
        """Return categories available for classifying datasets."""

        with database.transaction() as tx:
            categories = repository.list_categories(tx)

        return DatasetCategoryListResponse(items=categories)

    # ---------------------------------------------------------------- tags

    @router.get(
        "/tags",
        response_model=DatasetTagListResponse,
        summary="Suggest existing dataset tags",
    )
    def list_tags(
        prefix: str = Query(default="", max_length=30),
        limit: int = Query(default=10, ge=1, le=50),
    ) -> DatasetTagListResponse:
        """Return existing tags matching the requested prefix."""

        with database.transaction() as tx:
            tags = repository.suggest_tags(
                tx,
                prefix=prefix,
                limit=limit,
            )

        return DatasetTagListResponse(items=tags)

    # ---------------------------------------------------------------- creating

    @router.post(
        "/datasets",
        response_model=DatasetCreatedResponse,
        status_code=201,
        summary="Create a dataset",
    )
    def create_dataset(
        payload: DatasetCreateRequest,
        authenticated: Authenticated = Depends(current_user),
    ) -> DatasetCreatedResponse:
        """Create a dataset privately, together with its metadata and tags."""

        current_time = datetime.now(UTC)

        with database.transaction(write=True) as tx:
            if (
                payload.category_id is not None
                and not repository.category_exists(tx, payload.category_id)
            ):
                raise InvalidDataset()

            dataset = repository.create(
                tx,
                owner_id=authenticated.actor.user_id,
                title=payload.title,
                description=payload.description,
                visibility=Visibility.PRIVATE,
                now=current_time,
                license=payload.license,
                license_other=payload.license_other,
                long_description_md=payload.long_description_md,
                source_url=payload.source_url,
                category_id=payload.category_id,
                personal_data_legal_basis_confirmed=(
                    payload.personal_data_legal_basis_confirmed
                ),
            )

            tags = repository.add_tags(
                tx,
                dataset.id,
                payload.tags,
                current_time,
            )

            return dataset_created_json(dataset, tags)

    # ---------------------------------------------------------------- visibility

    @router.patch(
        "/datasets/{dataset_id}/visibility",
        response_model=DatasetListItem,
        summary="Change dataset visibility",
    )
    def change_visibility(
        dataset_id: str,
        payload: DatasetVisibilityRequest,
        authenticated: Authenticated = Depends(current_user),
    ) -> DatasetListItem:
        """Change visibility after the dataset has its first completed version."""

        current_time = datetime.now(UTC)

        with database.transaction(write=True) as tx:
            access = repository.access(tx, dataset_id, current_time)

            if access is None:
                raise dataset_not_found()

            # Only the owner can change dataset visibility.
            require(
                authenticated.actor,
                access,
                Action.EDIT,
                current_time,
            )

            # Public and Domain datasets must have a completed version.
            if (
                payload.visibility != Visibility.PRIVATE
                and not versions.has_any(tx, dataset_id)
            ):
                raise DatasetNotReady()

            changed = repository.set_visibility(
                tx,
                dataset_id,
                payload.visibility,
                current_time,
            )

            if not changed:
                raise dataset_not_found()

            updated = repository.get(tx, dataset_id)

            if updated is None:
                raise dataset_not_found()

            return dataset_json(updated)

    # ---------------------------------------------------------------- listing

    @router.get(
        "/datasets",
        response_model=DatasetListResponse,
        summary="List datasets visible to the current visitor",
    )
    def list_datasets(
        page: int = Query(default=1, ge=1),
        per_page: int = Query(default=20, ge=1, le=100),
        actor: Actor = Depends(optional_actor),
    ) -> DatasetListResponse:
        """Return visible datasets with pagination."""

        current_time = datetime.now(UTC)
        offset = (page - 1) * per_page

        # Both queries use the same transaction and timestamp.
        with database.transaction() as tx:
            total = repository.count_visible(tx, actor, current_time)

            records = repository.visible(
                tx,
                actor,
                current_time,
                limit=per_page,
                offset=offset,
            )

        return DatasetListResponse(
            items=[dataset_json(record) for record in records],
            page=page,
            per_page=per_page,
            total=total,
        )

    return router