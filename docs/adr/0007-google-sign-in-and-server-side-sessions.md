# 0007. Google sign-in with verified ID tokens and server-side sessions

Status: Accepted
Date: 2026-11-19

## Context
The SRS requires Google as the only way in for university accounts (FR-1.1), the `hd` hint sent to Google (FR-1.2), and, on the
backend, verification of the ID token's signature and rejection of any account whose `hd` is not allowed (FR-1.3). Sessions must use
HttpOnly, Secure, SameSite=Lax cookies, expire after 14 days of inactivity (FR-1.5) and be invalidated on the server at sign-out
(FR-1.6). Guest accounts created by an admin may sign in with any Google account while active (FR-1.3, section 4.6).

## Decision
- Authorization code flow with PKCE (S256), a random `state` and a `nonce`, kept in a short-lived signed cookie (an HMAC of
  SESSION_SECRET) so no server-side state is needed for a sign-in in progress.
- The ID token's signature is always verified against Google's published keys (cached, refreshed at most once a minute for an
  unknown key id), RS256 only, then issuer, audience, expiry, `nonce` and a verified email. Google documents that the signature may
  be skipped when the token comes straight from its token endpoint; the SRS asks for it, so it is verified anyway.
- Who may sign in is a separate decision (`signin.py`): the `hd` claim AND the email's own domain must both be allowed, checked on every
  sign-in; the only exception is an active temporary account, which is matched by email and linked to the Google `sub` the first time.
- Sessions are rows in the database; the cookie holds a random token and the database only its SHA-256. Every request re-reads the
  user, so suspension, expiry of a guest and role changes take effect at once; the idle window slides and is written at most every five minutes.
- Requests that change data and are authenticated by the cookie must also come from this site (`Origin`, or `Referer`), on top of SameSite=Lax.
- The flow is written as plain functions of plain values (`AuthService`); the FastAPI endpoints are thin adapters.

## Alternatives considered
Stateless signed-cookie sessions (cannot be revoked at sign-out or on suspension, against FR-1.6 and FR-29.4); a ready-made OAuth
library for the whole flow (more code we did not write, and none of it could be run in the development environment); skipping the
signature check (permitted by Google, refused by the SRS).

## Consequences
Each authenticated request costs one indexed lookup (and an occasional update). There is no absolute session lifetime, only inactivity,
as the SRS says; one can be added if the supervisor wants it. The Google endpoints and key URL are constants in `oidc.py`. A guest whose
Google address differs from the one the admin typed (for example dots in a Gmail address) is not found and is refused: the admin must use
the exact address Google reports.
