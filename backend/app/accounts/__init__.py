"""Account management rules: roles, quotas by role and the last-admin rule (F03)."""
from .memory import InMemoryUserStore
from .roles import (
    GB, MB, Account, AccountError, AccountSuspended, AuditEntry, InvalidRole, LastAdmin, RoleChangePlan,
    RoleService, RoleSettings, SuspensionPlan, TemporaryAccountRole, UserStore, initial_role,
    normalize_email, parse_admin_emails, plan_role_change, plan_suspension, quota_after_role_change,
)

__all__ = [
    "GB", "MB", "Account", "AccountError", "AccountSuspended", "AuditEntry", "InMemoryUserStore", "InvalidRole",
    "LastAdmin", "RoleChangePlan", "RoleService", "RoleSettings", "SuspensionPlan", "TemporaryAccountRole",
    "UserStore", "initial_role", "normalize_email", "parse_admin_emails", "plan_role_change",
    "plan_suspension", "quota_after_role_change",
]
