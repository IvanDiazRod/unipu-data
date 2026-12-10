"""Handles and slugs for the URL /{owner}/{dataset}: a handle, never the email address, goes in the URL."""
import itertools
import random

import pytest

from app.accounts.handles import (
    HANDLE_MAX, HANDLE_MIN, RESERVED_HANDLES, SLUG_MAX, fold, handle_candidates, handle_from_email,
    is_valid_handle, is_valid_slug, slugify,
)


def first(base, n=5):
    return list(itertools.islice(handle_candidates(base), n))


# ---------------------------------------------------------------- folding and slugs
@pytest.mark.parametrize("text, expected", [
    ("Đurđica Šarić", "djurdjica saric"), ("ČĆŽŠĐ", "cczsdj"), ("čćžšđ", "cczsdj"),
    ("Café Münster", "cafe munster"), ("Straße", "strasse"), ("Æsop Øl Łódź", "aesop ol lodz"), ("ﬁsh", "fish"),
])
def test_croatian_and_other_letters_are_folded_to_ascii(text, expected):
    assert fold(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("Zaposlenici 2026 (konačno)!", "zaposlenici-2026-konacno"),
    ("Đurđica Šarić", "djurdjica-saric"),
    ("  --a--b--  ", "a-b"), ("a   b\t\nc", "a-b-c"), ("A_B.C", "a-b-c"), ("2026", "2026"),
    ("", ""), ("!!!", ""), ("   ", ""), ("Привіт", ""), ("日本語", ""),
])
def test_slugify(text, expected):
    assert slugify(text) == expected


def test_slugify_respects_the_length_limit_and_never_ends_with_a_hyphen():
    assert len(slugify("a" * 500)) == SLUG_MAX
    cut = slugify("a" * 99 + " bbb")                          # the cut would fall right after the separator
    assert cut == "a" * 99 and not cut.endswith("-")
    assert slugify("abc def ghi", max_length=7) == "abc-def"
    assert slugify("abc def", max_length=4) == "abc"


@pytest.mark.parametrize("slug, valid", [("a", True), ("a-b", True), ("2026-report", True), ("a" * 100, True),
                                         ("a" * 101, False), ("", False), ("a--b", False), ("-a", False), ("a-", False),
                                         ("A", False), ("a_b", False), ("a b", False), ("č", False)])
def test_is_valid_slug(slug, valid):
    assert is_valid_slug(slug) is valid


def test_everything_slugify_returns_is_a_valid_slug_or_empty():
    rng = random.Random(1)
    alphabet = "abcXYZ 0189-_.!?čćžšđÉß日 \t\n"
    for _ in range(500):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        slug = slugify(text)
        assert slug == "" or is_valid_slug(slug), repr(text)


# ---------------------------------------------------------------- handles
@pytest.mark.parametrize("handle, valid", [
    ("ana", True), ("ana-horvat", True), ("a1-2b", True), ("123", True), ("a" * HANDLE_MAX, True),
    ("ab", False), ("a" * (HANDLE_MAX + 1), False), ("", False),
    ("a--b", False), ("-ana", False), ("ana-", False), ("Ana", False), ("ana_b", False), ("ana.b", False),
    ("ana b", False), ("đurđica", False), ("ana@unipu.hr", False),
])
def test_is_valid_handle(handle, valid):
    assert is_valid_handle(handle) is valid


def test_the_length_limits_are_the_documented_ones():
    assert (HANDLE_MIN, HANDLE_MAX) == (3, 32)
    assert is_valid_handle("a" * 3) and not is_valid_handle("a" * 2)


@pytest.mark.parametrize("word", sorted(RESERVED_HANDLES))
def test_reserved_words_are_never_valid_handles(word):
    assert not is_valid_handle(word) and not is_valid_handle(word.upper())


def test_every_top_level_route_of_the_application_is_reserved():
    """/healthz, /readyz and /api are served by the API and /api/docs by FastAPI: nobody may take those names."""
    for route in ("healthz", "readyz", "api", "docs", "admin", "auth", "login", "logout", "static", "assets"):
        assert route in RESERVED_HANDLES, route


def test_reserved_words_are_themselves_well_formed():
    for word in RESERVED_HANDLES:
        assert word == word.lower() and word.replace("-", "").isalnum() and word.isascii(), word


# ---------------------------------------------------------------- the first choice, from an email address
@pytest.mark.parametrize("email, expected", [
    ("ana.horvat@unipu.hr", "ana-horvat"),
    ("Đurđica.Šarić@unipu.hr", "djurdjica-saric"),
    ("  Ana@unipu.hr  ", "ana"),
    ("ana+newsletter@unipu.hr", "ana"),
    ("ana.horvat+x+y@unipu.hr", "ana-horvat"),
    ("123@unipu.hr", "123"),
    ("a@unipu.hr", "a-user"), ("ab@unipu.hr", "ab-user"), ("me@unipu.hr", "me-user"),
    ("ime.prezime.vrlo.dugo.prezime.dodatno@unipu.hr", "ime-prezime-vrlo-dugo-prezime-do"),
    ("---@x.hr", "user"), ("+tag@x.hr", "user"), ("", "user"),
])
def test_handle_from_email(email, expected):
    assert handle_from_email(email) == expected


def test_a_handle_from_email_never_contains_the_domain_or_the_address():
    for email in ("ana.horvat@unipu.hr", "marko@unipu.hr", "iva.sarić@unipu.hr"):
        handle = handle_from_email(email)
        assert "@" not in handle and "unipu" not in handle


def test_handle_from_email_is_never_longer_than_allowed():
    assert len(handle_from_email("x" * 200 + "@unipu.hr")) == HANDLE_MAX


# ---------------------------------------------------------------- candidates: every one valid, endless, in order
def test_normal_base():
    assert first("ana-horvat") == ["ana-horvat", "ana-horvat-2", "ana-horvat-3", "ana-horvat-4", "ana-horvat-5"]


def test_the_base_is_cleaned_first():
    assert first("Ana Horvat", 3) == ["ana-horvat", "ana-horvat-2", "ana-horvat-3"]
    assert first("Đurđica Šarić", 2) == ["djurdjica-saric", "djurdjica-saric-2"]


def test_a_reserved_word_is_never_offered_and_numbering_starts_at_one():
    assert first("admin", 3) == ["admin-1", "admin-2", "admin-3"]
    assert first("user", 2) == ["user-1", "user-2"]
    assert first("API", 2) == ["api-1", "api-2"]


@pytest.mark.parametrize("base", ["", "!!", "   ", "-", "日本語", "a", "ab"])
def test_an_unusable_base_still_gives_valid_handles(base):
    candidates = first(base, 4)
    assert all(is_valid_handle(c) for c in candidates) and len(set(candidates)) == 4


def test_an_unusable_base_never_yields_a_reserved_word():
    for base in ("", "!!", "Ana Horvat", "x" * 40, "-ab-", "user", "admin"):
        assert not set(first(base, 10)) & RESERVED_HANDLES, base


def test_long_bases_are_shortened_and_the_suffix_still_fits():
    base = "x" * 40
    candidates = first(base, 4)
    assert candidates[0] == "x" * HANDLE_MAX and candidates[1].endswith("-2") and candidates[2].endswith("-3")
    assert all(len(c) <= HANDLE_MAX and is_valid_handle(c) for c in candidates)


def test_truncation_never_leaves_a_hyphen_before_the_suffix():
    base = "a" * 29 + "-bcd"                                  # cutting to make room for "-2" would end on the hyphen
    candidates = first(base, 6)
    assert all(is_valid_handle(c) and "--" not in c for c in candidates)


def test_candidates_are_endless_and_never_repeat():
    sequence = first("ana", 300)
    assert len(sequence) == 300 and len(set(sequence)) == 300
    assert all(is_valid_handle(c) for c in sequence)
    assert sequence[-1] == "ana-300"


def test_candidates_stay_valid_for_big_numbers():
    assert is_valid_handle(first("x" * 32, 2000)[-1])


def test_candidates_are_deterministic():
    assert first("ana-horvat", 20) == first("ana-horvat", 20)


def test_every_candidate_is_valid_for_random_input():
    rng = random.Random(7)
    alphabet = "abcXYZ 0189-_.!?čćžšđÉß日@+ \t"
    for _ in range(300):
        base = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 50)))
        for candidate in first(base, 6):
            assert is_valid_handle(candidate), (base, candidate)


def test_from_an_email_to_a_free_handle():
    """What account creation does: take the first candidate that nobody has."""
    def free(email, taken):
        return next(c for c in handle_candidates(handle_from_email(email)) if c not in taken)

    assert free("ana.horvat@unipu.hr", set()) == "ana-horvat"
    assert free("ana.horvat@unipu.hr", {"ana-horvat"}) == "ana-horvat-2"
    assert free("ana.horvat@unipu.hr", {"ana-horvat", "ana-horvat-2", "ana-horvat-3"}) == "ana-horvat-4"
    assert free("admin@unipu.hr", set()) == "admin-1"                      # an admin's address does not give the "admin" route
    assert free("root@unipu.hr", {"root-1"}) == "root-2"
    assert free("+@unipu.hr", set()) == "user-1"
