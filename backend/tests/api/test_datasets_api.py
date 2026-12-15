
"""HTTP tests for the dataset catalogue, metadata and visibility."""

import hashlib
import uuid
from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from apisupport import Api, SITE
from dbsupport import database

from app.db.datasets import Datasets
from app.db.versions import NewFile, Versions
from app.permissions import Visibility


# ======================================================================================
# Test helpers
# ======================================================================================


def create_dataset(
    client,
    title="Publication test dataset",
    visibility="private",
):
    """Create a dataset through the HTTP API."""
    return client.post(
        "/api/v1/datasets",
        headers={"Origin": SITE},
        json={
            "title": title,
            "license": "cc0",
            "visibility": visibility,
            "personal_data_legal_basis_confirmed": True,
        },
    )


def add_completed_version(db, dataset_id, owner_id):
    """Insert a version directly for visibility endpoint tests.

    The upload endpoints and physical file transfers are tested separately
    in test_uploads_api.py. This helper only needs to establish that a
    completed version exists in the database.
    """
    now = datetime.now(UTC)
    data = b"id,value\n1,2\n"
    file_id = uuid.uuid4().hex

    with db.transaction(write=True) as tx:
        version, _ = Versions().create(
            tx,
            dataset_id=dataset_id,
            created_by=owner_id,
            files=[
                NewFile(
                    file_id=file_id,
                    filename="data.csv",
                    kind="csv",
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    storage_key=f"datasets/{dataset_id}/{file_id}",
                )
            ],
            now=now,
        )

    return version


# ======================================================================================
# Catalogue
# ======================================================================================


def test_catalogue_respects_visibility_and_pagination():
    with database("sqlite") as db:
        api = Api(db)
        user = api.client()

        try:
            owner_id = user.get("/api/v1/auth/me").json()["id"]
            repository = Datasets()
            current_time = datetime.now(UTC)

            with db.transaction(write=True) as tx:
                public_one = repository.create(
                    tx,
                    owner_id=owner_id,
                    title="Public dataset one",
                    visibility="public",
                    now=current_time,
                    dataset_id="public-one",
                )

                public_two = repository.create(
                    tx,
                    owner_id=owner_id,
                    title="Public dataset two",
                    visibility="public",
                    now=current_time,
                    dataset_id="public-two",
                )

                private = repository.create(
                    tx,
                    owner_id=owner_id,
                    title="Private dataset",
                    visibility="private",
                    now=current_time,
                    dataset_id="private-one",
                )

            anonymous = TestClient(
                api.app,
                base_url=SITE,
                follow_redirects=False,
            )

            try:
                # Anonymous visitors can see public datasets only.
                response = anonymous.get(
                    "/api/v1/datasets",
                    params={"page": 1, "per_page": 100},
                )

                assert response.status_code == 200

                payload = response.json()
                visible_ids = {item["id"] for item in payload["items"]}

                assert payload["total"] == 2
                assert visible_ids == {public_one.id, public_two.id}
                assert private.id not in visible_ids

                # Pagination returns the requested page.
                second_page = anonymous.get(
                    "/api/v1/datasets",
                    params={"page": 2, "per_page": 1},
                )

                assert second_page.status_code == 200
                assert second_page.json()["page"] == 2
                assert second_page.json()["per_page"] == 1
                assert second_page.json()["total"] == 2
                assert len(second_page.json()["items"]) == 1

            finally:
                anonymous.close()

            # The owner can also see their private dataset.
            owner_response = user.get("/api/v1/datasets")

            assert owner_response.status_code == 200

            owner_payload = owner_response.json()
            owner_ids = {item["id"] for item in owner_payload["items"]}

            assert owner_payload["total"] == 3
            assert owner_ids == {public_one.id, public_two.id, private.id}

        finally:
            user.close()
            api.close()


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"per_page": 0},
        {"per_page": 101},
    ],
)
def test_catalogue_rejects_invalid_pagination(params):
    with database("sqlite") as db:
        api = Api(db)

        try:
            with TestClient(
                api.app,
                base_url=SITE,
                follow_redirects=False,
            ) as client:
                response = client.get(
                    "/api/v1/datasets",
                    params=params,
                )

                assert response.status_code == 422
                assert response.json()["error"]["code"] == "validation_error"

        finally:
            api.close()


# ======================================================================================
# Dataset creation
# ======================================================================================


def test_dataset_creation_saves_metadata_and_tags():
    with database("sqlite") as db:
        api = Api(db)
        user = api.client()

        try:
            owner_id = user.get("/api/v1/auth/me").json()["id"]

            response = user.post(
                "/api/v1/datasets",
                headers={"Origin": SITE},
                json={
                    "title": "Istrian cardiovascular research",
                    "description": "Research dataset from the University of Pula.",
                    "long_description_md": "# Research\n\nCardiovascular data.",
                    "license": "cc_by_4_0",
                    "source_url": "https://example.org/research",
                    "category_id": "health",
                    "tags": ["Cardiology", "Public Health"],
                    "visibility": "public",
                    "personal_data_legal_basis_confirmed": True,
                },
            )

            assert response.status_code == 201

            payload = response.json()

            assert payload["owner_id"] == owner_id
            assert payload["slug"] == "istrian-cardiovascular-research"

            # A requested public dataset is initially stored as private.
            assert payload["visibility"] == "private"

            assert payload["license"] == "cc_by_4_0"
            assert payload["license_other"] is None
            assert payload["long_description_md"] == (
                "# Research\n\nCardiovascular data."
            )
            assert payload["source_url"] == "https://example.org/research"
            assert payload["category_id"] == "health"
            assert payload["tags"] == ["cardiology", "public health"]

            repository = Datasets()

            with db.transaction() as tx:
                dataset = repository.get(tx, payload["id"])

                assert dataset is not None
                assert dataset.personal_data_legal_basis_confirmed is True
                assert dataset.personal_data_confirmation_at is not None

                assert repository.tags_for(tx, dataset.id) == [
                    "cardiology",
                    "public health",
                ]

        finally:
            user.close()
            api.close()


def test_dataset_creation_requires_authentication():
    with database("sqlite") as db:
        api = Api(db)

        try:
            with TestClient(
                api.app,
                base_url=SITE,
                follow_redirects=False,
            ) as anonymous:
                response = anonymous.post(
                    "/api/v1/datasets",
                    headers={"Origin": SITE},
                    json={
                        "title": "Anonymous research dataset",
                        "license": "cc0",
                        "personal_data_legal_basis_confirmed": True,
                    },
                )

                assert response.status_code == 401
                assert response.json()["error"]["code"] == "unauthenticated"

        finally:
            api.close()


def test_dataset_creation_requires_legal_basis_confirmation():
    with database("sqlite") as db:
        api = Api(db)
        user = api.client()

        try:
            response = user.post(
                "/api/v1/datasets",
                headers={"Origin": SITE},
                json={
                    "title": "Research without confirmation",
                    "license": "cc0",
                    "personal_data_legal_basis_confirmed": False,
                },
            )

            assert response.status_code == 422
            assert response.json()["error"]["code"] == "validation_error"

        finally:
            user.close()
            api.close()


# ======================================================================================
# Dataset visibility
# ======================================================================================


@pytest.mark.parametrize("visibility", ["public", "domain"])
def test_dataset_cannot_be_published_before_its_first_version(visibility):
    with database("sqlite") as db:
        api = Api(db)
        user = api.client()

        try:
            dataset_response = create_dataset(
                user,
                visibility=visibility,
            )

            assert dataset_response.status_code == 201

            dataset = dataset_response.json()
            assert dataset["visibility"] == "private"

            response = user.patch(
                f"/api/v1/datasets/{dataset['id']}/visibility",
                headers={"Origin": SITE},
                json={"visibility": visibility},
            )

            assert response.status_code == 409
            assert response.json()["error"]["code"] == "dataset_not_ready"

            with db.transaction() as tx:
                stored = Datasets().get(tx, dataset["id"])

            assert stored is not None
            assert stored.visibility == Visibility.PRIVATE

        finally:
            user.close()
            api.close()


@pytest.mark.parametrize("visibility", ["public", "domain"])
def test_owner_can_publish_dataset_after_first_version(visibility):
    with database("sqlite") as db:
        api = Api(db)
        user = api.client()

        try:
            owner_id = user.get("/api/v1/auth/me").json()["id"]

            dataset_response = create_dataset(
                user,
                title=f"Research dataset {visibility}",
                visibility=visibility,
            )

            assert dataset_response.status_code == 201

            dataset = dataset_response.json()
            assert dataset["visibility"] == "private"

            version = add_completed_version(
                db,
                dataset["id"],
                owner_id,
            )

            assert version.number == 1

            with db.transaction() as tx:
                assert Versions().has_any(tx, dataset["id"]) is True

            response = user.patch(
                f"/api/v1/datasets/{dataset['id']}/visibility",
                headers={"Origin": SITE},
                json={"visibility": visibility},
            )

            assert response.status_code == 200
            assert response.json()["id"] == dataset["id"]
            assert response.json()["visibility"] == visibility

            with db.transaction() as tx:
                stored = Datasets().get(tx, dataset["id"])

            assert stored is not None
            assert stored.visibility == Visibility(visibility)

        finally:
            user.close()
            api.close()


def test_owner_can_set_dataset_private_without_a_version():
    with database("sqlite") as db:
        api = Api(db)
        user = api.client()

        try:
            dataset_response = create_dataset(
                user,
                visibility="public",
            )

            assert dataset_response.status_code == 201
            dataset = dataset_response.json()

            response = user.patch(
                f"/api/v1/datasets/{dataset['id']}/visibility",
                headers={"Origin": SITE},
                json={"visibility": "private"},
            )

            assert response.status_code == 200
            assert response.json()["visibility"] == "private"

            with db.transaction() as tx:
                stored = Datasets().get(tx, dataset["id"])

            assert stored.visibility == Visibility.PRIVATE

        finally:
            user.close()
            api.close()


def test_another_user_cannot_change_dataset_visibility():
    with database("sqlite") as db:
        api = Api(db)
        owner = api.client()

        stranger = api.client(
            {
                "sub": "g-stranger",
                "email": "stranger@unipu.hr",
                "name": "Stranger",
            }
        )

        try:
            dataset_response = create_dataset(owner)
            assert dataset_response.status_code == 201

            dataset = dataset_response.json()

            response = stranger.patch(
                f"/api/v1/datasets/{dataset['id']}/visibility",
                headers={"Origin": SITE},
                json={"visibility": "public"},
            )

            assert response.status_code == 404
            assert response.json()["error"]["code"] == "not_found"

            with db.transaction() as tx:
                stored = Datasets().get(tx, dataset["id"])

            assert stored is not None
            assert stored.visibility == Visibility.PRIVATE

        finally:
            stranger.close()
            owner.close()
            api.close()


def test_changing_visibility_requires_authentication():
    with database("sqlite") as db:
        api = Api(db)

        try:
            with TestClient(
                api.app,
                base_url=SITE,
                follow_redirects=False,
            ) as anonymous:
                response = anonymous.patch(
                    "/api/v1/datasets/example/visibility",
                    headers={"Origin": SITE},
                    json={"visibility": "public"},
                )

                assert response.status_code == 401
                assert response.json()["error"]["code"] == "unauthenticated"

        finally:
            api.close()


def test_changing_visibility_rejects_invalid_values():
    with database("sqlite") as db:
        api = Api(db)
        user = api.client()

        try:
            dataset_response = create_dataset(user)
            assert dataset_response.status_code == 201

            dataset = dataset_response.json()

            response = user.patch(
                f"/api/v1/datasets/{dataset['id']}/visibility",
                headers={"Origin": SITE},
                json={"visibility": "secret"},
            )

            assert response.status_code == 422
            assert response.json()["error"]["code"] == "validation_error"

        finally:
            user.close()
            api.close()