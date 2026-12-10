"""Who may sign in, and what happens the first time (F01: FR-1.3, FR-1.4; FR-3.2; FR-29.2, FR-29.3).

`oidc.py` says who Google vouches for. This module decides what that means for us:

* A domain account must come from an allowed domain: Google's `hd` claim AND the email's own domain are checked, on EVERY sign-in,
  so an account that stops belonging to the domain cannot keep signing in (FR-1.3). A personal Gmail has no `hd` and is refused.
* The only exception is the email of an ACTIVE temporary account created by an admin (FR-1.3, section 4.6): it may sign in with any
  Google account, until it expires or is suspended. A temporary account is never created here, only matched.
* The first time, a domain user is created as a Student, or as an Admin if the email is in ADMIN_EMAILS (FR-1.4, FR-3.2).
* The Google `sub` is the stable identity. An existing account without one (a temporary account that has never signed in) is linked
  to the first verified Google identity with that email; an account already linked to a DIFFERENT Google identity is refused.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.db.connection import IntegrityError, Tx
from app.db.users import AccountAlreadyExists, UserRecord, Users
from app.permissions import AccountType

from .oidc import AuthError, GoogleIdentity


class DomainNotAllowed(AuthError):
    status_code, code = 403, "domain_not_allowed"
    message = "Only accounts from the university can sign in."


class AccountDisabled(AuthError):
    status_code, code = 403, "account_disabled"
    message = "This account is suspended or has expired. Contact an administrator."


class AccountConflict(AuthError):
    status_code, code = 409, "account_conflict"
    message = "This email address is already used by a different Google account. Contact an administrator."


@dataclass(frozen=True)
class SignInResult:
    user: UserRecord
    created: bool
    linked: bool          # a Google identity was attached to an existing account for the first time


def domain_allowed(identity: GoogleIdentity, allowed_domains: frozenset[str]) -> bool:
    """FR-1.3: the `hd` claim AND the email's domain must both be in the allowed list (exact match, no subdomains)."""
    email_domain = identity.email.rpartition("@")[2]
    return identity.hd is not None and identity.hd in allowed_domains and email_domain in allowed_domains


def _may_sign_in(user: UserRecord, now: datetime) -> bool:
    if user.suspended:
        return False
    return not (user.account_type == AccountType.TEMPORARY and user.expires_at is not None and user.expires_at <= now)


def sign_in(tx: Tx, users: Users, identity: GoogleIdentity, allowed_domains: frozenset[str], now: datetime) -> SignInResult:
    """Find or create the user for a verified Google identity, or raise DomainNotAllowed, AccountDisabled or AccountConflict."""
    linked = False
    user = users.by_google_sub(tx, identity.sub)
    if user is None:
        existing = users.by_email(tx, identity.email)
        if existing is not None:
            if existing.google_sub is not None and existing.google_sub != identity.sub:
                raise AccountConflict("email belongs to a different Google identity")
            user, linked = existing, existing.google_sub is None

    created = False
    if user is None:
        if not domain_allowed(identity, allowed_domains):
            raise DomainNotAllowed(f"hd={identity.hd!r} email_domain={identity.email.rpartition('@')[2]!r}")
        try:
            with tx.savepoint():
                user = users.create(tx, email=identity.email, now=now, display_name=identity.name, google_sub=identity.sub)
            created = True
        except (AccountAlreadyExists, IntegrityError):               # another request created it a moment ago
            user = users.by_google_sub(tx, identity.sub) or users.by_email(tx, identity.email)
            if user is None or (user.google_sub not in (None, identity.sub)):
                raise AccountConflict("could not create or find the account") from None
            linked = user.google_sub is None
    elif user.account_type == AccountType.TEMPORARY:
        if not _may_sign_in(user, now):
            raise AccountDisabled("temporary account is suspended or expired")      # the FR-1.3 exception only covers ACTIVE ones
    else:
        if not domain_allowed(identity, allowed_domains):
            raise DomainNotAllowed(f"existing account, hd={identity.hd!r}")
        if not _may_sign_in(user, now):
            raise AccountDisabled("account is suspended")

    if linked:
        changed = tx.execute("UPDATE users SET google_sub = :sub WHERE id = :id AND google_sub IS NULL",
                             {"sub": identity.sub, "id": user.id})
        if changed != 1 and (users.get(tx, user.id).google_sub != identity.sub):
            raise AccountConflict("the account was linked to another Google identity meanwhile")
    if not user.display_name and identity.name:
        tx.execute("UPDATE users SET display_name = :name WHERE id = :id AND display_name = ''", {"name": identity.name, "id": user.id})
    users.touch(tx, user.id, now)
    return SignInResult(users.get(tx, user.id), created, linked)
