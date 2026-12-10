"""Dataset permissions: the single function that decides who may see or change a dataset (F02, F04)."""
from .models import (
    AccessDenied, AccountType, Action, Actor, DatasetAccess, Decision, Forbidden, NotFound,
    Outcome, Principal, Reason, Role, Unauthenticated, Visibility,
)
from .policy import (
    RULES, VisibilityScope, authorize, can_download, can_view, dataset_not_found,
    effective_visibility, require, resolve, scope_allows, visible_scope,
)

__all__ = [
    "AccessDenied", "AccountType", "Action", "Actor", "DatasetAccess", "Decision", "Forbidden",
    "NotFound", "Outcome", "Principal", "Reason", "Role", "Unauthenticated", "Visibility",
    "RULES", "VisibilityScope", "authorize", "can_download", "can_view", "dataset_not_found",
    "effective_visibility", "require", "resolve", "scope_allows", "visible_scope",
]
