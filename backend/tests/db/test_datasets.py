"""Datasets in the database, and the proof that the SQL listing follows the permission rules. SQLite and PostgreSQL."""
import itertools
from datetime import UTC, datetime, timedelta

import pytest
from dbsupport import BACKENDS, NOW, add_dataset, add_user, database

from app.db.datasets import Datasets, InvalidDataset, SlugTaken
from app.db.users import Users
from app.permissions import (
    AccountType, Actor, DatasetAccess, Role, Visibility, can_view, scope_allows, visible_scope,
)

D, U = Datasets(), Users()
LATER, EARLIER = NOW + timedelta(days=30), NOW - timedelta(days=1)


def ids(rows):
    return [r.id for r in rows]


# ---------------------------------------------------------------- creating
@pytest.mark.parametrize("backend", BACKENDS)
def test_slugs_are_made_from_the_title_and_numbered_when_taken(backend):
    with database(backend) as db, db.transaction() as tx:
        a, b = (U.create(tx, email=f"{n}@unipu.hr", now=NOW) for n in ("a", "b"))
        slugs = [D.create(tx, owner_id=a.id, title=t, visibility="private", now=NOW).slug
                 for t in ("Heart Disease 2026!", "heart disease 2026", "Zaposlenici (konačno)", "!!!", "   x   ")]
        other = D.create(tx, owner_id=b.id, title="Heart Disease 2026", visibility="private", now=NOW).slug
    assert slugs == ["heart-disease-2026", "heart-disease-2026-2", "zaposlenici-konacno", "dataset", "x"]
    assert other == "heart-disease-2026"                       # another owner: the same URL name is fine


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_explicit_slug_must_be_free_for_that_owner(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            a = U.create(tx, email="a@unipu.hr", now=NOW)
            D.create(tx, owner_id=a.id, title="One", visibility="public", now=NOW, slug="my-data")
        with pytest.raises(SlugTaken) as error:
            with db.transaction() as tx:
                D.create(tx, owner_id=a.id, title="Two", visibility="public", now=NOW, slug="MY-DATA")
        assert error.value.status_code == 409 and error.value.code == "slug_taken"


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("title, visibility", [("", "public"), ("   ", "public"), ("Ok", "secret"), ("Ok", "")])
def test_invalid_datasets_are_refused(backend, title, visibility):
    with database(backend) as db, db.transaction() as tx:
        a = U.create(tx, email="a@unipu.hr", now=NOW)
        with pytest.raises(InvalidDataset):
            D.create(tx, owner_id=a.id, title=title, visibility=visibility, now=NOW)


@pytest.mark.parametrize("backend", BACKENDS)
def test_losing_a_race_for_a_slug_picks_the_next_one_without_breaking_the_transaction(backend):
    class Blind(Datasets):
        once = True

        def by_owner_slug(self, tx, owner_id, slug):
            if Blind.once and slug == "data":
                Blind.once = False
                return None
            return super().by_owner_slug(tx, owner_id, slug)

    with database(backend) as db, db.transaction() as tx:
        a = U.create(tx, email="a@unipu.hr", now=NOW)
        D.create(tx, owner_id=a.id, title="Data", visibility="public", now=NOW)
        assert Blind().create(tx, owner_id=a.id, title="Data", visibility="public", now=NOW).slug == "data-2"
        assert D.create(tx, owner_id=a.id, title="Other", visibility="public", now=NOW).slug == "other"


@pytest.mark.parametrize("backend", BACKENDS)
def test_lookups(backend):
    with database(backend) as db, db.transaction() as tx:
        a = U.create(tx, email="a@unipu.hr", now=NOW)
        d = D.create(tx, owner_id=a.id, title="Heart", visibility="domain", now=NOW, description="About hearts")
        assert D.get(tx, d.id) == D.by_owner_slug(tx, a.id, "HEART") == d
        assert (d.visibility, d.description, d.hidden, d.deleted_at, d.created_at) == (Visibility.DOMAIN, "About hearts", False, None, NOW)
        assert D.get(tx, "nope") is None and D.by_owner_slug(tx, a.id, "nope") is None and D.by_owner_slug(tx, "x", "heart") is None


# ---------------------------------------------------------------- changing
@pytest.mark.parametrize("backend", BACKENDS)
def test_visibility_hiding_and_soft_delete(backend):
    with database(backend) as db, db.transaction() as tx:
        a = U.create(tx, email="a@unipu.hr", now=NOW)
        d = D.create(tx, owner_id=a.id, title="Heart", visibility="private", now=NOW)
        assert D.set_visibility(tx, d.id, "public", LATER) and D.set_hidden(tx, d.id, True, LATER)
        changed = D.get(tx, d.id)
        assert (changed.visibility, changed.hidden, changed.updated_at) == (Visibility.PUBLIC, True, LATER)
        assert D.soft_delete(tx, d.id, LATER) and D.get(tx, d.id).deleted_at == LATER
        assert D.soft_delete(tx, d.id, LATER) is False                          # already deleted
        assert D.restore(tx, d.id, LATER) and D.get(tx, d.id).deleted_at is None
        assert D.restore(tx, d.id, LATER) is False                              # not deleted any more
        assert not D.set_visibility(tx, "nope", "public", NOW) and not D.set_hidden(tx, "nope", True, NOW)
        with pytest.raises(ValueError):
            D.set_visibility(tx, d.id, "secret", NOW)


@pytest.mark.parametrize("backend", BACKENDS)
def test_restoring_is_refused_if_the_url_name_was_taken_meanwhile(backend):
    with database(backend) as db, db.transaction() as tx:
        a = U.create(tx, email="a@unipu.hr", now=NOW)
        first = D.create(tx, owner_id=a.id, title="Data", visibility="public", now=NOW)
        D.soft_delete(tx, first.id, NOW)
        second = D.create(tx, owner_id=a.id, title="Data", visibility="public", now=NOW)
        assert second.slug == "data"                                             # the deleted one freed it
        with pytest.raises(SlugTaken):
            D.restore(tx, first.id, NOW)


@pytest.mark.parametrize("backend", BACKENDS)
def test_sharing(backend):
    with database(backend) as db, db.transaction() as tx:
        a, b, c = (U.create(tx, email=f"{n}@unipu.hr", now=NOW) for n in ("a", "b", "c"))
        d = D.create(tx, owner_id=a.id, title="Heart", visibility="private", now=NOW)
        assert D.share(tx, d.id, b.id, NOW) and D.share(tx, d.id, c.id, NOW)
        assert D.share(tx, d.id, b.id, NOW) is False                             # already shared
        assert D.share(tx, d.id, a.id, NOW) is False                             # the owner does not need a share
        assert D.share(tx, "nope", b.id, NOW) is False
        assert D.shared_with(tx, d.id) == frozenset({b.id, c.id})
        assert D.unshare(tx, d.id, b.id) and D.unshare(tx, d.id, b.id) is False
        assert D.shared_with(tx, d.id) == frozenset({c.id})


# ---------------------------------------------------------------- paging
@pytest.mark.parametrize("backend", BACKENDS)
def test_listing_is_newest_first_and_pages_are_consistent(backend):
    with database(backend) as db, db.transaction() as tx:
        a = U.create(tx, email="a@unipu.hr", now=NOW)
        made = [D.create(tx, owner_id=a.id, title=f"Set {i}", visibility="public", now=NOW + timedelta(minutes=i)) for i in range(7)]
        anyone = Actor.anonymous()
        everything = ids(D.visible(tx, anyone, LATER, limit=100))
        assert everything == [d.id for d in reversed(made)] and D.count_visible(tx, anyone, LATER) == 7
        pages = [ids(D.visible(tx, anyone, LATER, limit=3, offset=o)) for o in (0, 3, 6, 9)]
        assert [len(p) for p in pages] == [3, 3, 1, 0] and list(itertools.chain(*pages)) == everything
        assert len(D.visible(tx, anyone, LATER, limit=0)) == 1 and len(D.visible(tx, anyone, LATER, limit=10_000)) == 7


# ---------------------------------------------------------------- the world used to compare SQL with the rules
OWNERS = {                                   # name -> (columns, is the owner disabled at NOW?)
    "o_ok": ({}, False),
    "o_susp": ({"suspended": True}, True),
    "o_exp": ({"account_type": "temporary", "expires_at": EARLIER, "quota_bytes": 0}, True),
    "o_edge": ({"account_type": "temporary", "expires_at": NOW, "quota_bytes": 0}, True),        # expires exactly now
    "o_tmp": ({"account_type": "temporary", "expires_at": LATER, "quota_bytes": 0}, False),
}
EXTRA_ACTORS = {                             # people who own nothing
    "viewer": {}, "other": {}, "teacher": {"role": "instructor"}, "boss": {"role": "admin"}, "banned": {"suspended": True},
    "t_free": {"account_type": "temporary", "expires_at": LATER, "quota_bytes": 0},
    "t_restr": {"account_type": "temporary", "expires_at": LATER, "quota_bytes": 0, "restricted_to_shared": True},
    "t_old": {"account_type": "temporary", "expires_at": EARLIER, "quota_bytes": 0},
}


def build_world(db):
    """5 owners x 3 visibilities x hidden x deleted x shared-with-viewer = 120 datasets. Returns what each should look like."""
    expected = {}
    with db.transaction() as tx:
        for name, (columns, _) in OWNERS.items():
            add_user(tx, name, **columns)
        for name, columns in EXTRA_ACTORS.items():
            add_user(tx, name, **columns)
        number = 0
        for owner, visibility, hidden, deleted, shared in itertools.product(OWNERS, ("public", "domain", "private"), (False, True), (False, True), (False, True)):
            number += 1
            dataset_id = f"d{number:03d}"
            add_dataset(tx, dataset_id, owner, visibility, hidden=hidden, deleted_at=NOW if deleted else None)
            if shared:
                tx.execute("INSERT INTO dataset_shares VALUES (:d, 'viewer', :n)", {"d": dataset_id, "n": NOW})
            expected[dataset_id] = DatasetAccess(
                owner_id=owner, visibility=Visibility(visibility), shared_with=frozenset({"viewer"} if shared else ()),
                deleted=deleted, hidden=hidden, owner_disabled=OWNERS[owner][1], dataset_id=dataset_id)
    return expected


def actors(db):
    """Every kind of person, built from what is stored."""
    with db.transaction() as tx:
        people = {name: U.get(tx, name).to_actor() for name in list(OWNERS) + list(EXTRA_ACTORS)}
    people["anonymous"] = Actor.anonymous()
    people["boss_by_api_key"] = Actor("boss", role=Role.ADMIN, via_api_key=True)
    return people


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_loaded_snapshot_of_every_dataset_is_what_was_stored(backend):
    with database(backend) as db:
        expected = build_world(db)
        with db.transaction() as tx:
            for dataset_id, access in expected.items():
                assert D.access(tx, dataset_id, NOW) == access, dataset_id
            assert D.access(tx, "nope", NOW) is None


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_owner_whose_account_expires_later_disables_the_datasets_at_that_moment(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "guest", account_type="temporary", expires_at=LATER, quota_bytes=0)
            add_dataset(tx, "d", "guest", "public")
            assert D.access(tx, "d", LATER - timedelta(seconds=1)).owner_disabled is False
            assert D.access(tx, "d", LATER).owner_disabled is True                        # now >= expires_at
            assert D.access(tx, "d", LATER + timedelta(days=1)).owner_disabled is True
            nobody = Actor.anonymous()
            assert ids(D.visible(tx, nobody, LATER - timedelta(seconds=1))) == ["d"]
            assert ids(D.visible(tx, nobody, LATER)) == []                                # Private at once, no job needed


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_sql_listing_equals_the_permission_rules_for_every_combination(backend):
    """The proof that the database layer implements `visible_scope` exactly: for every actor and every dataset, the SQL
    list contains the dataset if and only if `scope_allows` says so; and for every dataset that is not deleted that is
    also exactly `can_view`. (A deleted dataset can be viewed by an admin but is never listed: it has its own trash view.)"""
    with database(backend) as db:
        expected = build_world(db)
        people = actors(db)
        everything = sorted(expected)
        with db.transaction() as tx:
            for name, actor in people.items():
                listed = set(ids(D.visible(tx, actor, NOW, limit=500)))
                scope = visible_scope(actor, NOW)
                by_scope = {i for i in everything if scope_allows(scope, expected[i])}
                by_view = {i for i in everything if not expected[i].deleted and can_view(actor, expected[i], NOW)}
                assert listed == by_scope, f"{name}: SQL differs from scope_allows in {sorted(listed ^ by_scope)[:5]}"
                assert listed == by_view, f"{name}: SQL differs from can_view in {sorted(listed ^ by_view)[:5]}"
                assert D.count_visible(tx, actor, NOW) == len(listed)
                assert not {i for i in listed if expected[i].deleted}, f"{name} sees a deleted dataset"


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_comparison_is_not_vacuous(backend):
    """Hand-counted expectations, so that 'SQL equals the rules' cannot be true just because both are empty."""
    with database(backend) as db:
        build_world(db)
        people = actors(db)
        with db.transaction() as tx:
            count = {name: D.count_visible(tx, actor, NOW) for name, actor in people.items()}
        # 60 datasets are not deleted. An admin sees them all; through an API key an admin is an ordinary user.
        assert count["boss"] == 60 and count["boss_by_api_key"] == count["other"]
        # Anonymous: Public, not hidden, owner not disabled (2 owners) x 2 (shared or not) = 4.
        assert count["anonymous"] == 4
        # Domain user: Public + Domain of the 2 enabled owners, not hidden: 2 x 2 x 2 = 8.
        assert count["other"] == count["teacher"] == count["t_free"] == 8                # an instructor gets nothing extra
        # ... plus what is shared with them and not hidden (15 = every owner x 3 visibilities, even a disabled owner's) ...
        # of which 4 (the Public/Domain ones of the enabled owners) were already counted: 8 + 15 - 4 = 19.
        assert count["viewer"] == 19
        # A temporary account restricted to shared datasets loses the Domain level and keeps Public.
        assert count["t_restr"] == 4
        # Suspended, expired, and expiring-this-instant accounts act as an anonymous visitor.
        assert count["banned"] == count["t_old"] == count["anonymous"] == 4
        # An enabled owner sees all of their own live datasets (12) plus the 8 public/domain of others... minus overlaps.
        assert count["o_ok"] > count["other"] and count["o_ok"] >= 12


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_dataset_you_cannot_see_is_missing_from_the_list_but_the_owner_always_sees_their_own(backend):
    with database(backend) as db:
        with db.transaction() as tx:
            add_user(tx, "owner")
            add_user(tx, "other")
            add_dataset(tx, "mine", "owner", "private", hidden=True)
            add_dataset(tx, "gone", "owner", "public", deleted_at=NOW)
            owner, other = U.get(tx, "owner").to_actor(), U.get(tx, "other").to_actor()
            assert ids(D.visible(tx, owner, NOW)) == ["mine"]                 # hidden by a moderator: the owner still sees it
            assert ids(D.visible(tx, other, NOW)) == []
