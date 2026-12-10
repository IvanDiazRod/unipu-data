"""Shared builders for the permission tests: one actor of each kind and a dataset factory."""
from datetime import UTC, datetime, timedelta

from app.permissions import AccountType, Actor, DatasetAccess, Role, Visibility

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
OWNER_ID = "owner"
SHARED_ID = "shared_user"
IN_30_DAYS = NOW + timedelta(days=30)


def make_actors() -> dict[str, Actor]:
    return {
        "anonymous": Actor.anonymous(),
        "student": Actor("student"),
        "instructor": Actor("instructor", role=Role.INSTRUCTOR),
        "temporary": Actor("temporary", account_type=AccountType.TEMPORARY, expires_at=IN_30_DAYS),
        "temporary_restricted": Actor("temporary_restricted", account_type=AccountType.TEMPORARY,
                                      expires_at=IN_30_DAYS, restricted_to_shared=True),
        "shared": Actor(SHARED_ID),
        "owner": Actor(OWNER_ID),
        "admin": Actor("admin", role=Role.ADMIN),
    }


ACTORS = make_actors()
ACTOR_NAMES = list(ACTORS)


def dataset(visibility: Visibility, **changes) -> DatasetAccess:
    values = {"owner_id": OWNER_ID, "visibility": visibility, "shared_with": frozenset({SHARED_ID})}
    values.update(changes)
    return DatasetAccess(**values)
