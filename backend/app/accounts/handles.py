"""Handles and slugs for the public URL `/{owner}/{dataset}` (decision: a handle, never the email, in the URL).

Pure text rules, no database. A handle is 3 to 32 characters of a-z, 0-9 and single hyphens, starts and ends
with a letter or digit, and is not a word the application itself uses as a route. Croatian letters are folded
(č, ć -> c, š -> s, ž -> z, đ -> dj) so that `Đurđica Šarić` becomes `djurdjica-saric`.
"""
from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Iterator

HANDLE_MIN, HANDLE_MAX = 3, 32
SLUG_MAX = 100

# Words the web app or the API uses as the first part of a URL: a person must not be able to take them.
RESERVED_HANDLES = frozenset({
    "about", "admin", "api", "assets", "auth", "dataset", "datasets", "docs", "explore", "healthz", "help",
    "login", "logout", "me", "new", "notebooks", "privacy", "profile", "readyz", "root", "search", "settings",
    "static", "support", "terms", "unipu", "user", "users", "www",
})

_FOLD = str.maketrans({"đ": "dj", "Đ": "dj", "ß": "ss", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe", "ø": "o",
                       "Ø": "o", "ł": "l", "Ł": "l"})
_HANDLE = re.compile(r"[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9]))*")
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def fold(text: str) -> str:
    """Lower case ASCII letters and digits only where possible: accents removed, other characters kept."""
    decomposed = unicodedata.normalize("NFKD", text.translate(_FOLD))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def slugify(text: str, max_length: int = SLUG_MAX) -> str:
    """'Zaposlenici 2026 (konačno)!' -> 'zaposlenici-2026-konacno'. Empty if nothing usable is left."""
    slug = re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")
    return slug[:max_length].rstrip("-")


def is_valid_slug(slug: str) -> bool:
    return 1 <= len(slug) <= SLUG_MAX and _SLUG.fullmatch(slug) is not None


def is_valid_handle(handle: str) -> bool:
    return (HANDLE_MIN <= len(handle) <= HANDLE_MAX and _HANDLE.fullmatch(handle) is not None
            and handle not in RESERVED_HANDLES)


def handle_from_email(email: str) -> str:
    """The first choice of handle for a new account: the part of the address before the @ (and before a +tag)."""
    local = email.strip().partition("@")[0].partition("+")[0]
    base = slugify(local, HANDLE_MAX)
    if len(base) < HANDLE_MIN:
        base = (base + "-user")[:HANDLE_MAX].strip("-") if base else "user"
    if len(base) < HANDLE_MIN:
        base = "user"
    return base


def handle_candidates(base: str) -> Iterator[str]:
    """`ana-horvat`, `ana-horvat-2`, `ana-horvat-3`, ... an endless supply, EVERY one of them a valid handle.

    The base is cleaned first (`Ana Horvat` -> `ana-horvat`). If it cannot be used as it is (a reserved word such as
    `admin`, or too short) the numbering starts at 1 (`admin-1`, `admin-2`). Whether a name is already taken is for
    the caller to check: take the first candidate that is free.
    """
    stem = slugify(base, HANDLE_MAX) or "member"
    if len(stem) < HANDLE_MIN:
        stem = (stem + "-member")[:HANDLE_MAX].strip("-")
    if is_valid_handle(stem):
        yield stem
        first = 2
    else:
        first = 1
    for number in itertools.count(first):
        suffix = f"-{number}"
        candidate = stem[: HANDLE_MAX - len(suffix)].rstrip("-") + suffix
        if is_valid_handle(candidate):
            yield candidate
