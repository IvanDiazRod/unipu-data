"""Chunked uploads end to end at the service level: quota, chunks, resume, content checks, versions, concurrency. SQLite and PostgreSQL."""
import hashlib
import json
import random
import tempfile
import threading
from contextlib import contextmanager
from datetime import timedelta

import pytest
from dbsupport import BACKENDS, NOW, database

from app.accounts import MB
from app.core.settings import Settings
from app.db.datasets import Datasets
from app.db.users import Users
from app.ingest import LoadError
from app.permissions import Actor, Forbidden, NotFound, Role, Unauthenticated
from app.uploads.errors import (
    ChunkChecksumMismatch, FileTooLarge, InvalidChunk, InvalidUpload, QuotaExceeded, StoredDataChanged, TooManyUploads,
    UploadClosed, UploadExpired, UploadIncomplete,
)
from app.uploads.service import UploadService, chunk_key, clean_filename, kind_of
from app.uploads.storage import FilesystemStorage

ENV = {"SESSION_SECRET": "s3cret-" + "x" * 40, "DATABASE_URL": "postgresql+psycopg://u:p@db/unipu", "VALKEY_URL": "redis://v:6379/0"}
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
CHUNK = 16                                                     # tiny chunks keep the tests fast; the real size is a setting


class World:
    def __init__(self, db, storage, service, settings=None):
        self.db, self.storage, self.service = db, storage, service
        self.users, self.datasets = Users((settings or Settings.from_env(ENV)).role_settings()), Datasets()
        with db.transaction() as tx:
            self.owner = self.users.create(tx, email="owner@unipu.hr", now=NOW)
            self.other = self.users.create(tx, email="other@unipu.hr", now=NOW)
            self.dataset = self.datasets.create(tx, owner_id=self.owner.id, title="Heart", visibility="private", now=NOW).id
        self.actor = self.owner.to_actor()

    def used(self, user=None):
        with self.db.transaction() as tx:
            return self.users.get(tx, (user or self.owner).id).used_bytes

    def start(self, name="data.csv", size=40, actor=None, now=NOW):
        return self.service.start(actor or self.actor, self.dataset, name, size, now)

    def send(self, session, data, now=NOW, order=None, actor=None):
        pieces = [data[i:i + session.chunk_size] for i in range(0, len(data), session.chunk_size)] or [b""]
        for n in (order if order is not None else range(len(pieces))):
            self.service.put_chunk(actor or self.actor, session.upload_id, n, pieces[n], None, now)
        return len(pieces)

    def upload(self, name, data, now=NOW):
        session = self.start(name, len(data), now=now)
        self.send(session, data, now)
        return session

    def row(self, query, **params):
        with self.db.transaction() as tx:
            return tx.one(query, params)

    def scalar(self, query, **params):
        with self.db.transaction() as tx:
            return tx.scalar(query, params)

    def status_of(self, upload_id):
        return self.scalar("SELECT status FROM uploads WHERE id = :id", id=upload_id)

    def stored(self, prefix=""):
        return self.storage.keys(prefix or "uploads") + (self.storage.keys("datasets") if not prefix else [])

    def invariant(self):
        """What is counted as used equals what is reserved by live sessions plus what versions store."""
        owner = self.owner.id
        reserved = self.scalar("SELECT COALESCE(SUM(declared_size), 0) FROM uploads WHERE owner_id = :o AND status IN ('open', 'completing')", o=owner)
        stored = self.scalar("SELECT COALESCE(SUM(total_bytes), 0) FROM dataset_versions WHERE created_by = :o", o=owner)
        assert self.used() == reserved + stored, f"used {self.used()} != reserved {reserved} + stored {stored}"


@contextmanager
def world(backend, **env):
    settings = Settings.from_env({**ENV, **{k: str(v) for k, v in env.items()}})
    with database(backend) as db, tempfile.TemporaryDirectory() as directory:
        storage = FilesystemStorage(directory + "/store")
        service = UploadService(settings, db, storage)
        service.chunk_size = CHUNK
        yield World(db, storage, service, settings)


CSV = b"id,name,score\n" + b"".join(f"{i},person{i},{i * 3}\n".encode() for i in range(1, 11))
EXE = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 64


# ---------------------------------------------------------------- file names
@pytest.mark.parametrize("raw, expected", [
    ("data.csv", "data.csv"), ("../../etc/passwd.csv", "passwd.csv"), ("C:\\Users\\ana\\Desktop\\data.xlsx", "data.xlsx"),
    ("  my   data  (final).csv ", "my data (final).csv"), ("tab\tinside\nname.csv", "tabinsidename.csv"), ("a\x00b.csv", "ab.csv"),
    ("Zaposlenici čšž.CSV", "Zaposlenici čšž.CSV"), ("/", None), ("", None), ("...", None), (".", None), (5, None), (None, None),
])
def test_file_names_are_cleaned_or_refused(raw, expected):
    if expected is None:
        with pytest.raises(InvalidUpload):
            clean_filename(raw)
    else:
        assert clean_filename(raw) == expected


def test_a_very_long_name_keeps_its_extension():
    name = clean_filename("x" * 500 + ".csv")
    assert len(name) == 200 and name.endswith(".csv")
    assert len(clean_filename("y" * 500)) == 200


@pytest.mark.parametrize("name, kind", [("a.csv", "csv"), ("a.TSV", "tsv"), ("a.xlsx", "xlsx"), ("a.xls", "xls"), ("a.json", "json"),
                                        ("a.jsonl", "jsonl"), ("my.data.CSV", "csv")])
def test_supported_formats(name, kind):
    assert kind_of(name) == kind


@pytest.mark.parametrize("name", ["a.exe", "a.txt", "a", ".csv", "a.csv.gz", "a.xlsm", "a.pdf", "a.parquet", "a."])
def test_unsupported_formats_are_refused_with_the_supported_list(name):
    with pytest.raises(LoadError) as error:
        kind_of(name)
    assert error.value.code == "unsupported_extension" and "XLSX" in error.value.message


# ---------------------------------------------------------------- starting an upload
@pytest.mark.parametrize("backend", BACKENDS)
def test_starting_reserves_the_quota_and_describes_the_session(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        assert (session.size, session.chunk_size, session.total_chunks, session.status) == (40, CHUNK, 3, "open")
        assert session.expires_at == NOW + 24 * HOUR and len(session.upload_id) == 32 and session.filename == "data.csv"
        assert w.used() == 40 and session.to_dict()["total_chunks"] == 3
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_real_chunk_size_is_eight_mebibytes(backend):
    with database(backend) as db, tempfile.TemporaryDirectory() as directory:
        w = World(db, FilesystemStorage(directory), UploadService(Settings.from_env(ENV), db, FilesystemStorage(directory)))
        session = w.start("big.csv", 20 * MB)
        assert session.chunk_size == 8 * MB and session.total_chunks == 3
        assert w.start("one.csv", 8 * MB).total_chunks == 1 and w.start("two.csv", 8 * MB + 1).total_chunks == 2


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name", ["data.exe", "notes.txt", "noextension", "archive.csv.gz"])
def test_an_unsupported_type_is_refused_before_anything_is_reserved(backend, name):
    with world(backend) as w:
        with pytest.raises(LoadError) as error:
            w.start(name, 100)
        assert error.value.code == "unsupported_extension" and w.used() == 0


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("size", [0, -5, 1.5, "100", None, True, [1]])
def test_a_size_that_is_not_a_positive_whole_number_is_refused(backend, size):
    with world(backend) as w:
        with pytest.raises((LoadError, InvalidUpload)):
            w.start("data.csv", size)
        assert w.used() == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_limit_for_one_file_is_enforced_before_anything_is_sent(backend):
    with world(backend, MAX_FILE_MB=1) as w:
        w.start("ok.csv", 1 * MB)
        with pytest.raises(FileTooLarge) as error:
            w.start("big.csv", 1 * MB + 1)
        assert error.value.status_code == 413 and "limit for one file is 1 MB" in error.value.message
        assert w.used() == 1 * MB


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_file_that_does_not_fit_the_quota_is_refused_up_front_with_the_numbers(backend):
    """FR-26.2: rejected before the transfer starts."""
    with world(backend, STUDENT_QUOTA_MB=1) as w:
        first = w.start("a.csv", 600_000)
        with pytest.raises(QuotaExceeded) as error:
            w.start("b.csv", 500_000)                                      # 600,000 + 500,000 > 1 MiB (1,048,576)
        assert error.value.status_code == 413 and "left of your 1 MB quota" in error.value.message
        assert w.used() == 600_000
        w.start("c.csv", 1_048_576 - 600_000)                              # exactly what is left fits
        assert w.used() == 1_048_576
        w.service.abort(w.actor, first.upload_id, NOW)
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_at_most_ten_unfinished_uploads(backend):
    with world(backend) as w:
        sessions = [w.start(f"f{i}.csv", 10) for i in range(10)]
        with pytest.raises(TooManyUploads) as error:
            w.start("one-too-many.csv", 10)
        assert error.value.status_code == 429 and w.used() == 100
        w.service.abort(w.actor, sessions[0].upload_id, NOW)
        w.start("fits-now.csv", 10)
        assert w.start("later.csv", 10, now=NOW + 25 * HOUR).status == "open"           # the others have expired by then


# ---------------------------------------------------------------- who may upload
@pytest.mark.parametrize("backend", BACKENDS)
def test_only_the_owner_may_upload_a_version(backend):
    with world(backend) as w:
        with pytest.raises(Unauthenticated):
            w.start(actor=Actor.anonymous())
        with pytest.raises(NotFound):
            w.start(actor=w.other.to_actor())                              # a private dataset does not exist for others
        with pytest.raises(Forbidden):
            w.start(actor=Actor("boss", role=Role.ADMIN))                  # an admin can see it but not add to it
        with pytest.raises(NotFound):
            w.service.start(w.actor, "no-such-dataset", "a.csv", 10, NOW)
        assert w.used() == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_deleted_or_inaccessible_dataset_cannot_be_uploaded_to(backend):
    with world(backend) as w:
        with w.db.transaction() as tx:
            w.datasets.soft_delete(tx, w.dataset, NOW)
        with pytest.raises(NotFound):
            w.start()
        suspended = Actor(w.owner.id, suspended=True)
        with w.db.transaction() as tx:
            w.datasets.restore(tx, w.dataset, NOW)
        with pytest.raises((NotFound, Unauthenticated, Forbidden)):
            w.start(actor=suspended)


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_guest_without_upload_rights_cannot_upload(backend):
    with world(backend) as w:
        with w.db.transaction() as tx:
            guest = w.users.create(tx, email="g@example.org", now=NOW, account_type="temporary", expires_at=NOW + 30 * DAY, upload_allowed=False)
            owned = w.datasets.create(tx, owner_id=guest.id, title="Mine", visibility="private", now=NOW).id
        with pytest.raises(Forbidden):
            w.service.start(guest.to_actor(), owned, "a.csv", 10, NOW)


# ---------------------------------------------------------------- sending chunks
@pytest.mark.parametrize("backend", BACKENDS)
def test_chunks_in_any_order_complete_the_upload(backend):
    with world(backend) as w:
        session = w.start("data.csv", len(CSV))
        total = session.total_chunks
        assert total == -(-len(CSV) // CHUNK)
        w.send(session, CSV, order=list(reversed(range(total))))
        assert w.service.status(w.actor, session.upload_id, NOW).received == tuple(range(total))


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_interrupted_upload_can_be_resumed(backend):
    with world(backend) as w:
        session = w.start("data.csv", len(CSV))
        w.send(session, CSV, order=[0, 2])
        status = w.service.status(w.actor, session.upload_id, NOW)
        assert status.received == (0, 2) and status.status == "open" and status.total_chunks == session.total_chunks
        missing = [n for n in range(status.total_chunks) if n not in status.received]
        w.send(session, CSV, order=missing)
        assert len(w.service.status(w.actor, session.upload_id, NOW).received) == status.total_chunks


@pytest.mark.parametrize("backend", BACKENDS)
def test_sending_a_chunk_again_is_harmless_and_a_changed_one_replaces_it(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        a = b"a" * CHUNK
        result = w.service.put_chunk(w.actor, session.upload_id, 0, a, None, NOW)
        assert (result.received, result.total, result.complete) == (1, 3, False)
        assert w.service.put_chunk(w.actor, session.upload_id, 0, a, None, NOW).received == 1
        b = b"b" * CHUNK
        assert w.service.put_chunk(w.actor, session.upload_id, 0, b, None, NOW).received == 1
        assert w.storage.keys(f"uploads/{session.upload_id}") == [chunk_key(session.upload_id, 0, hashlib.sha256(b).hexdigest())]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("n", [-1, 3, 99, "1", None, True, 1.5])
def test_chunk_numbers_outside_the_upload_are_refused(backend, n):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        with pytest.raises(InvalidChunk):
            w.service.put_chunk(w.actor, session.upload_id, n, b"x" * CHUNK, None, NOW)
        assert w.stored() == []


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("n, size", [(0, CHUNK - 1), (0, CHUNK + 1), (0, 0), (2, CHUNK), (2, 7)])
def test_every_chunk_must_have_exactly_the_expected_size(backend, n, size):
    with world(backend) as w:
        session = w.start("data.csv", 40)                                  # chunks of 16, 16 and 8
        with pytest.raises(InvalidChunk) as error:
            w.service.put_chunk(w.actor, session.upload_id, n, b"x" * size, None, NOW)
        assert "exactly" in error.value.message and w.stored() == []


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_last_chunk_may_be_shorter(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        assert w.service.put_chunk(w.actor, session.upload_id, 2, b"x" * 8, None, NOW).received == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_damaged_chunk_is_refused_when_its_checksum_does_not_match(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        data = b"a,b\n1,2\n3,4,5\n6\n"[:CHUNK].ljust(CHUNK, b" ")
        good = hashlib.sha256(data).hexdigest()
        with pytest.raises(ChunkChecksumMismatch):
            w.service.put_chunk(w.actor, session.upload_id, 0, data, "0" * 64, NOW)
        assert w.stored() == []
        assert w.service.put_chunk(w.actor, session.upload_id, 0, data, good.upper(), NOW).received == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_binary_file_renamed_to_csv_is_refused_at_the_first_chunk_and_the_quota_comes_back(backend):
    """FR-6.8: nobody should have to send 500 MB to be told it is a program."""
    with world(backend) as w:
        session = w.start("report.csv", 500)
        assert w.used() == 500
        with pytest.raises(LoadError) as error:
            w.service.put_chunk(w.actor, session.upload_id, 0, EXE[:CHUNK].ljust(CHUNK, b"\0"), None, NOW)
        assert error.value.code == "unsupported_content" and "Windows program" in error.value.message
        assert w.used() == 0 and w.status_of(session.upload_id) == "aborted" and w.stored() == []
        with pytest.raises(UploadClosed):
            w.service.put_chunk(w.actor, session.upload_id, 1, b"x" * CHUNK, None, NOW)
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_ordinary_text_in_the_first_chunk_is_fine(backend):
    with world(backend) as w:
        session = w.start("data.csv", len(CSV))
        assert w.service.put_chunk(w.actor, session.upload_id, 0, CSV[:CHUNK], None, NOW).received == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_chunks_of_a_closed_or_expired_session_are_refused(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        with pytest.raises(UploadExpired):
            w.service.put_chunk(w.actor, session.upload_id, 0, b"x" * CHUNK, None, NOW + 24 * HOUR)
        w.service.abort(w.actor, session.upload_id, NOW)
        with pytest.raises(UploadClosed):
            w.service.put_chunk(w.actor, session.upload_id, 0, b"x" * CHUNK, None, NOW)


@pytest.mark.parametrize("backend", BACKENDS)
def test_nobody_else_can_see_or_change_an_upload(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        stranger = w.other.to_actor()
        for call in (lambda: w.service.put_chunk(stranger, session.upload_id, 0, b"x" * CHUNK, None, NOW),
                     lambda: w.service.status(stranger, session.upload_id, NOW), lambda: w.service.abort(stranger, session.upload_id, NOW),
                     lambda: w.service.put_chunk(w.actor, "no-such-upload", 0, b"x", None, NOW),
                     lambda: w.service.status(w.actor, "no-such-upload", NOW)):
            with pytest.raises(NotFound):
                call()
        with pytest.raises(Unauthenticated):
            w.service.status(Actor.anonymous(), session.upload_id, NOW)
        assert w.status_of(session.upload_id) == "open" and w.used() == 40


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_storage_failure_while_saving_a_chunk_leaves_no_record(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        original = w.storage.put

        def broken(key, data):
            raise OSError("disk full")

        w.storage.put = broken
        with pytest.raises(OSError):
            w.service.put_chunk(w.actor, session.upload_id, 0, b"x" * CHUNK, None, NOW)
        w.storage.put = original
        assert w.service.status(w.actor, session.upload_id, NOW).received == ()


@pytest.mark.parametrize("backend", BACKENDS)
def test_chunks_sent_in_parallel_all_arrive(backend):
    with world(backend) as w:
        data = bytes(range(256)) * 4
        session = w.start("data.csv", len(data))
        pieces = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]
        barrier, errors = threading.Barrier(len(pieces)), []

        def send(n):
            barrier.wait()
            try:
                w.service.put_chunk(w.actor, session.upload_id, n, pieces[n], None, NOW)
            except Exception as error:               # noqa: BLE001
                errors.append(repr(error))

        threads = [threading.Thread(target=send, args=(n,)) for n in range(len(pieces))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors
        assert w.service.status(w.actor, session.upload_id, NOW).received == tuple(range(len(pieces)))


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_session_that_belongs_to_somebody_else_is_invisible_even_on_my_own_dataset(backend):
    """The owner check is a second line of defence: it must not depend on the dataset's owner being the only one who can start sessions."""
    with world(backend) as w:
        with w.db.transaction(write=True) as tx:
            foreign = w.service.uploads.create(tx, dataset_id=w.dataset, owner_id=w.other.id, filename="x.csv", kind="csv", size=10,
                                               chunk_size=CHUNK, now=NOW, expires_at=NOW + DAY)
        for call in (lambda: w.service.status(w.actor, foreign.id, NOW), lambda: w.service.abort(w.actor, foreign.id, NOW),
                     lambda: w.service.put_chunk(w.actor, foreign.id, 0, b"x" * 10, None, NOW),
                     lambda: w.service.finalize(w.actor, w.dataset, [foreign.id], None, NOW)):
            with pytest.raises(NotFound):
                call()


@pytest.mark.parametrize("backend", BACKENDS)
def test_losing_access_in_the_middle_of_an_upload_stops_it(backend):
    """The permission is checked again on every call, not only when the session starts."""
    with world(backend) as w:
        session = w.start("data.csv", 40)
        w.service.put_chunk(w.actor, session.upload_id, 0, b"a" * CHUNK, None, NOW)
        with w.db.transaction(write=True) as tx:
            w.datasets.soft_delete(tx, w.dataset, NOW)                          # the dataset is deleted meanwhile
        for call in (lambda: w.service.put_chunk(w.actor, session.upload_id, 1, b"b" * CHUNK, None, NOW),
                     lambda: w.service.status(w.actor, session.upload_id, NOW), lambda: w.service.abort(w.actor, session.upload_id, NOW),
                     lambda: w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW)):
            with pytest.raises(NotFound):
                call()
        with w.db.transaction(write=True) as tx:
            w.datasets.restore(tx, w.dataset, NOW)
        assert w.service.status(w.actor, session.upload_id, NOW).received == (0,)       # restored: carry on where it stopped


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_guest_whose_upload_right_is_withdrawn_cannot_go_on(backend):
    with world(backend) as w:
        with w.db.transaction(write=True) as tx:
            guest = w.users.create(tx, email="g@example.org", now=NOW, account_type="temporary", expires_at=NOW + 30 * DAY)
            dataset = w.datasets.create(tx, owner_id=guest.id, title="Guest data", visibility="private", now=NOW).id
            tx.execute("UPDATE users SET quota_bytes = :q WHERE id = :id", {"q": 10 * MB, "id": guest.id})
        with w.db.transaction() as tx:
            actor = w.users.get(tx, guest.id).to_actor()
        session = w.service.start(actor, dataset, "a.csv", 40, NOW)
        with w.db.transaction(write=True) as tx:
            tx.execute("UPDATE users SET upload_allowed = :a WHERE id = :id", {"a": False, "id": guest.id})
            changed = w.users.get(tx, guest.id).to_actor()
        for call in (lambda: w.service.put_chunk(changed, session.upload_id, 0, b"a" * CHUNK, None, NOW),
                     lambda: w.service.status(changed, session.upload_id, NOW)):
            with pytest.raises(Forbidden):
                call()


# ---------------------------------------------------------------- cancelling and expiring
@pytest.mark.parametrize("backend", BACKENDS)
def test_cancelling_gives_the_quota_back_exactly_once_and_deletes_the_chunks(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        w.service.put_chunk(w.actor, session.upload_id, 0, b"a" * CHUNK, None, NOW)
        assert w.stored() != [] and w.used() == 40
        w.service.abort(w.actor, session.upload_id, NOW)
        w.service.abort(w.actor, session.upload_id, NOW)                          # cancelling twice is fine
        assert w.used() == 0 and w.stored() == [] and w.status_of(session.upload_id) == "aborted"
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_expiry_cleans_up_forgotten_uploads_and_never_refunds_twice(backend):
    with world(backend) as w:
        old = w.start("old.csv", 40)
        w.service.put_chunk(w.actor, old.upload_id, 0, b"a" * CHUNK, None, NOW)
        young = w.start("young.csv", 30, now=NOW + 20 * HOUR)
        later = NOW + 25 * HOUR
        assert w.service.expire(later) == 1 and w.service.expire(later) == 0
        assert w.status_of(old.upload_id) == "expired" and w.status_of(young.upload_id) == "open"
        assert w.used() == 30 and w.storage.keys(f"uploads/{old.upload_id}") == []
        assert w.service.expire(NOW + 50 * HOUR) == 1 and w.used() == 0
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_finalise_that_never_finished_is_cleaned_up_an_hour_after_expiry(backend):
    with world(backend) as w:
        session = w.start("data.csv", 40)
        w.send(session, b"x" * 40)
        with w.db.transaction(write=True) as tx:
            tx.execute("UPDATE uploads SET status = 'completing' WHERE id = :id", {"id": session.upload_id})      # a crashed finalise
        assert w.service.expire(NOW + 24 * HOUR + 30 * 60 * timedelta(seconds=1)) == 0                           # 30 minutes late: wait
        assert w.service.expire(NOW + 25 * HOUR) == 1 and w.used() == 0 and w.status_of(session.upload_id) == "expired"


@pytest.mark.parametrize("backend", BACKENDS)
def test_cleaning_up_respects_the_batch_limit(backend):
    with world(backend) as w:
        for i in range(4):
            w.start(f"f{i}.csv", 10)
        assert w.service.expire(NOW + 30 * HOUR, limit=3) == 3 and w.service.expire(NOW + 30 * HOUR) == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_cancelling_and_expiring_at_the_same_moment_refund_only_once(backend):
    with world(backend) as w:
        for _ in range(12):
            session = w.start("a.csv", 40)
            barrier = threading.Barrier(2)
            outcomes = []

            def cancel():
                barrier.wait()
                try:
                    w.service.abort(w.actor, session.upload_id, NOW)
                    outcomes.append("cancelled")
                except Exception as error:               # noqa: BLE001
                    outcomes.append(repr(error))

            def expire():
                barrier.wait()
                outcomes.append(f"expired {w.service.expire(NOW + 25 * HOUR)}")

            threads = [threading.Thread(target=cancel), threading.Thread(target=expire)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert w.used() == 0, outcomes                              # refunded once, never twice (that would go negative: a CHECK refuses)
            assert w.status_of(session.upload_id) in ("aborted", "expired")
            w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_two_cleanups_at_once_refund_each_session_once(backend):
    with world(backend) as w:
        for i in range(5):
            w.start(f"f{i}.csv", 10)
        barrier, counts = threading.Barrier(3), []

        def clean():
            barrier.wait()
            counts.append(w.service.expire(NOW + 30 * HOUR))

        threads = [threading.Thread(target=clean) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sum(counts) == 5 and w.used() == 0
        w.invariant()


# ---------------------------------------------------------------- finishing: a new immutable version
@pytest.mark.parametrize("backend", BACKENDS)
def test_finishing_uploads_creates_version_one_with_the_files(backend):
    with world(backend) as w:
        a, b = w.upload("people.csv", CSV), w.upload("notes.json", json.dumps([{"a": 1}, {"a": 2}]).encode())
        result = w.service.finalize(w.actor, w.dataset, [a.upload_id, b.upload_id], "  first load  ", NOW + HOUR)
        version, files = result.version, {f.filename: f for f in result.files}
        assert (version.number, version.note, version.dataset_id, version.created_by) == (1, "first load", w.dataset, w.owner.id)
        assert version.total_bytes == len(CSV) + len(json.dumps([{"a": 1}, {"a": 2}])) and version.profile_status == "pending"
        assert version.created_at == NOW + HOUR
        assert files["people.csv"].kind == "csv" and files["notes.json"].kind == "json" and files["people.csv"].size_bytes == len(CSV)
        assert files["people.csv"].sha256 == hashlib.sha256(CSV).hexdigest()
        with w.storage.open(files["people.csv"].storage_key) as handle:
            assert handle.read() == CSV                                       # the stored file is exactly what was sent
        assert files["people.csv"].storage_key.startswith(f"datasets/{w.dataset}/")
        assert w.status_of(a.upload_id) == "completed" and w.row("SELECT version_id FROM uploads WHERE id = :i", i=a.upload_id)["version_id"] == version.id
        assert w.storage.keys("uploads") == []                                # the chunks were deleted
        assert w.used() == version.total_bytes                                # the bytes stay counted: they are the version now
        from app.db.connection import to_datetime
        assert to_datetime(w.scalar("SELECT updated_at FROM datasets WHERE id = :d", d=w.dataset)) == NOW + HOUR      # the dataset changed now
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_each_new_upload_is_a_new_immutable_version(backend):
    with world(backend) as w:
        first = w.service.finalize(w.actor, w.dataset, [w.upload("a.csv", CSV).upload_id], None, NOW)
        second = w.service.finalize(w.actor, w.dataset, [w.upload("a.csv", CSV + b"11,x,33\n", now=NOW + DAY).upload_id], "added a row", NOW + DAY)
        assert (first.version.number, second.version.number) == (1, 2)
        with w.storage.open(first.files[0].storage_key) as handle:
            assert handle.read() == CSV                                       # version 1 is untouched
        with w.storage.open(second.files[0].storage_key) as handle:
            assert handle.read().endswith(b"11,x,33\n")
        assert first.files[0].storage_key != second.files[0].storage_key
        assert w.used() == len(CSV) * 2 + len(b"11,x,33\n")                   # full snapshots: both versions count
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_kind_is_the_one_found_in_the_content(backend):
    with world(backend) as w:
        jsonl = b'{"a": 1}\n{"a": 2}\n{"a": 3}\n'
        result = w.service.finalize(w.actor, w.dataset, [w.upload("lines.json", jsonl).upload_id], None, NOW)
        assert result.files[0].kind == "jsonl"                                # a .json that is really JSON Lines


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("ids", [None, [], "abc", [5], [""], ["a", "a"], ["x"] * 21, {"a": 1}])
def test_a_malformed_finish_request_is_refused(backend, ids):
    with world(backend) as w:
        with pytest.raises(InvalidUpload):
            w.service.finalize(w.actor, w.dataset, ids, None, NOW)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("note", [5, ["x"], "n" * 501])
def test_a_malformed_note_is_refused(backend, note):
    with world(backend) as w:
        session = w.upload("a.csv", CSV)
        with pytest.raises(InvalidUpload):
            w.service.finalize(w.actor, w.dataset, [session.upload_id], note, NOW)
        assert w.status_of(session.upload_id) == "open"


@pytest.mark.parametrize("backend", BACKENDS)
def test_finishing_needs_every_chunk_and_changes_nothing_when_one_is_missing(backend):
    with world(backend) as w:
        session = w.start("data.csv", len(CSV))
        w.send(session, CSV, order=[0, 1])
        with pytest.raises(UploadIncomplete) as error:
            w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW)
        assert "missing chunks" in error.value.message and "data.csv" in error.value.message
        assert w.status_of(session.upload_id) == "open"                       # still open: the rest can be sent
        w.send(session, CSV, order=list(range(2, session.total_chunks)))
        assert w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW).version.number == 1


@pytest.mark.parametrize("backend", BACKENDS)
def test_only_the_owners_own_uploads_for_this_dataset_can_be_finished(backend):
    with world(backend) as w:
        mine = w.upload("a.csv", CSV)
        with w.db.transaction() as tx:
            other_dataset = w.datasets.create(tx, owner_id=w.owner.id, title="Other", visibility="private", now=NOW).id
        for call in (lambda: w.service.finalize(w.other.to_actor(), w.dataset, [mine.upload_id], None, NOW),
                     lambda: w.service.finalize(w.actor, other_dataset, [mine.upload_id], None, NOW),
                     lambda: w.service.finalize(w.actor, w.dataset, ["no-such-upload"], None, NOW),
                     lambda: w.service.finalize(w.actor, "no-such-dataset", [mine.upload_id], None, NOW)):
            with pytest.raises(NotFound):
                call()
        with pytest.raises(Unauthenticated):
            w.service.finalize(Actor.anonymous(), w.dataset, [mine.upload_id], None, NOW)
        with pytest.raises(Forbidden):
            w.service.finalize(Actor("boss", role=Role.ADMIN), w.dataset, [mine.upload_id], None, NOW)
        assert w.status_of(mine.upload_id) == "open"


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_finished_or_expired_upload_cannot_be_finished_again(backend):
    with world(backend) as w:
        done = w.upload("a.csv", CSV)
        w.service.finalize(w.actor, w.dataset, [done.upload_id], None, NOW)
        with pytest.raises(UploadClosed):
            w.service.finalize(w.actor, w.dataset, [done.upload_id], None, NOW)
        old = w.upload("b.csv", CSV)
        with pytest.raises(UploadExpired):
            w.service.finalize(w.actor, w.dataset, [old.upload_id], None, NOW + 25 * HOUR)


# ---------------------------------------------------------------- content checks when finishing (FR-6.8)
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_binary_hidden_after_a_text_first_chunk_is_caught_when_finishing(backend):
    with world(backend) as w:
        data = b"id,name\n1,ana\n" + b"\x00\x01\x02\x03" * 40                   # looks like text at first
        session = w.upload("sneaky.csv", data)
        with pytest.raises(LoadError) as error:
            w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW)
        assert error.value.code == "binary_file"
        assert w.status_of(session.upload_id) == "aborted" and w.used() == 0 and w.stored() == []
        assert w.scalar("SELECT count(*) FROM dataset_versions") == 0
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_json_saved_as_csv_is_a_mismatch(backend):
    with world(backend) as w:
        session = w.upload("really.csv", json.dumps([{"a": 1}]).encode() * 3)
        with pytest.raises(LoadError) as error:
            w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW)
        assert error.value.code == "extension_mismatch" and "looks like JSON" in error.value.message


@pytest.mark.parametrize("backend", BACKENDS)
def test_one_bad_file_cancels_only_itself_and_the_others_can_be_finished(backend):
    with world(backend) as w:
        good, bad = w.upload("good.csv", CSV), w.upload("bad.csv", b"id\n1\n" + b"\x00" * 50)
        with pytest.raises(LoadError):
            w.service.finalize(w.actor, w.dataset, [good.upload_id, bad.upload_id], None, NOW)
        assert w.status_of(good.upload_id) == "open" and w.status_of(bad.upload_id) == "aborted"
        assert w.storage.keys("datasets") == [] and w.used() == len(CSV)        # nothing half-built, only the bad file's quota refunded
        retry = w.service.finalize(w.actor, w.dataset, [good.upload_id], None, NOW)
        assert retry.version.number == 1 and w.used() == len(CSV)
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_data_that_changed_on_disk_is_detected_when_putting_the_file_together(backend):
    with world(backend) as w:
        session = w.upload("a.csv", CSV)
        key = w.storage.keys(f"uploads/{session.upload_id}")[0]
        with w.storage.local_file(key) as path:
            path.write_bytes(b"X" * path.stat().st_size)                         # corrupt it behind our back
        with pytest.raises(StoredDataChanged):
            w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW)
        assert w.status_of(session.upload_id) == "open" and w.storage.keys("datasets") == [] and w.used() == len(CSV)
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_database_failure_while_creating_the_version_leaves_things_as_they_were(backend):
    with world(backend) as w:
        session = w.upload("a.csv", CSV)
        original = w.service.versions.create

        def broken(*args, **kwargs):
            raise RuntimeError("database went away")

        w.service.versions.create = broken
        with pytest.raises(RuntimeError):
            w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW)
        w.service.versions.create = original
        assert w.status_of(session.upload_id) == "open" and w.storage.keys("datasets") == [] and w.used() == len(CSV)
        assert w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW).version.number == 1
        w.invariant()


# ---------------------------------------------------------------- concurrency
@pytest.mark.parametrize("backend", BACKENDS)
def test_two_finish_requests_for_the_same_upload_make_exactly_one_version(backend):
    with world(backend) as w:
        session = w.upload("a.csv", CSV)
        barrier, outcomes = threading.Barrier(2), []

        def finish():
            barrier.wait()
            try:
                outcomes.append(w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW).version.number)
            except UploadClosed:
                outcomes.append("closed")
            except Exception as error:               # noqa: BLE001
                outcomes.append(repr(error))

        threads = [threading.Thread(target=finish) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(map(str, outcomes)) == ["1", "closed"], outcomes
        assert w.scalar("SELECT count(*) FROM dataset_versions") == 1 and len(w.storage.keys("datasets")) == 1 and w.used() == len(CSV)
        w.invariant()


@pytest.mark.parametrize("backend", BACKENDS)
def test_uploads_finished_at_the_same_moment_get_different_version_numbers(backend):
    with world(backend) as w:
        sessions = [w.upload(f"f{i}.csv", CSV) for i in range(5)]
        barrier, numbers, errors = threading.Barrier(5), [], []

        def finish(session):
            barrier.wait()
            try:
                numbers.append(w.service.finalize(w.actor, w.dataset, [session.upload_id], None, NOW).version.number)
            except Exception as error:               # noqa: BLE001
                errors.append(repr(error))

        threads = [threading.Thread(target=finish, args=(s,)) for s in sessions]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors
        assert sorted(numbers) == [1, 2, 3, 4, 5]
        w.invariant()


# ---------------------------------------------------------------- the quota never drifts
@pytest.mark.parametrize("backend", BACKENDS)
def test_whatever_happens_the_counted_bytes_equal_reservations_plus_stored_versions(backend):
    """Random starts, chunks, cancellations, expiries and versions: the invariant must hold after every single step."""
    rng = random.Random(2027)
    with world(backend) as w:
        open_sessions, clock = [], NOW
        for step in range(120):
            clock += timedelta(minutes=rng.randint(0, 90))
            action = rng.choice(["start", "start", "send", "send", "finish", "abort", "expire", "bad"])
            try:
                if action == "start":
                    data = CSV[: rng.randint(14, len(CSV))]
                    open_sessions.append((w.start("d.csv", len(data), now=clock), data))
                elif action == "send" and open_sessions:
                    session, data = rng.choice(open_sessions)
                    w.send(session, data, now=clock)
                elif action == "finish" and open_sessions:
                    session, _ = open_sessions.pop(rng.randrange(len(open_sessions)))
                    w.service.finalize(w.actor, w.dataset, [session.upload_id], None, clock)
                elif action == "abort" and open_sessions:
                    session, _ = open_sessions.pop(rng.randrange(len(open_sessions)))
                    w.service.abort(w.actor, session.upload_id, clock)
                elif action == "expire":
                    w.service.expire(clock)
                elif action == "bad":
                    session = w.start("bad.csv", 60, now=clock)
                    open_sessions.append((session, b"id\n" + b"\x00" * 57))
            except (UploadClosed, UploadExpired, UploadIncomplete, TooManyUploads, QuotaExceeded, LoadError, NotFound):
                pass
            w.invariant()
        assert w.used() >= 0
