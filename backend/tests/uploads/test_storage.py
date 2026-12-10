"""The file system storage: keys, atomic writes, reading, deleting, and refusing anything that could leave the root."""
import os
import tempfile
import time
from pathlib import Path

import pytest

from app.uploads.storage import (
    TEMP_PREFIX,
    FilesystemStorage,
    InvalidKey,
    ObjectNotFound,
    StorageError,
    check_key,
)


def storage():
    directory = tempfile.TemporaryDirectory()
    return directory, FilesystemStorage(Path(directory.name) / "store")


# ---------------------------------------------------------------- keys
@pytest.mark.parametrize(
    "key",
    [
        "a",
        "uploads/0123456789abcdef/000003",
        "datasets/d1/f1",
        "files/a.b-c_d",
        "a/b/c/d/e/f",
        "x" * 64,
        "0abc",
        "a.b",
    ],
)
def test_valid_keys(key):
    assert check_key(key) == key


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/",
        "/etc/passwd",
        "../outside",
        "a/../b",
        "a/..",
        "..",
        ".hidden",
        "a/.hidden",
        ".tmp-x",
        "A/b",
        "UPPER",
        "a b",
        "a//b",
        "a/",
        "/a",
        "a\\b",
        "a\x00b",
        "é",
        "x" * 65,
        "a/b/c/d/e/f/g",
        "-leading",
        "a/-leading",
        "a/b/",
        "a:b",
        "a?b",
        "a*b",
        "a\nb",
        None,
        5,
    ],
)
def test_keys_that_could_escape_or_confuse_are_refused(key):
    with pytest.raises(InvalidKey):
        check_key(key)


def test_every_operation_checks_the_key():
    directory, store = storage()
    with directory:
        calls = (
            lambda: store.put("../x", b"1"),
            lambda: store.open("../x"),
            lambda: store.exists("../x"),
            lambda: store.size("../x"),
            lambda: store.delete("../x"),
            lambda: store.delete_prefix("../x"),
            lambda: store.keys("../x"),
            lambda: store.put_stream("/abs", [b"x"]),
            lambda: store.local_file("../x").__enter__(),
        )
        for call in calls:
            with pytest.raises(InvalidKey):
                call()
        assert not (Path(directory.name) / "x").exists()


def test_a_symlink_cannot_be_used_to_leave_the_root():
    directory, store = storage()
    with directory:
        outside = Path(directory.name) / "outside"
        outside.mkdir()
        (outside / "secret").write_bytes(b"secret")
        store.put("a/b", b"x")
        link = store.root / "evil"

        try:
            os.symlink(outside, link, target_is_directory=True)
        except OSError as error:
            # Windows may deny symlink creation unless Developer Mode or the
            # required privilege is enabled. Skip only for that specific case;
            # other errors must still fail the test.
            if getattr(error, "winerror", None) == 1314:
                pytest.skip(
                    "This Windows process does not have permission to create symbolic links."
                )
            raise

        with pytest.raises(InvalidKey):
            store.open("evil/secret")
        with pytest.raises(InvalidKey):
            store.put("evil/new", b"x")
        assert not (outside / "new").exists()


# ---------------------------------------------------------------- no side effects
def test_building_a_storage_creates_nothing():
    directory, store = storage()
    with directory:
        assert (
            not store.root.exists()
            and store.keys("a") == []
            and store.delete_prefix("a") == 0
            and store.purge_temporary() == 0
        )
        assert not store.root.exists() and store.exists("a") is False


# ---------------------------------------------------------------- writing and reading
def test_put_and_read_back():
    directory, store = storage()
    with directory:
        store.put("uploads/u1/000000", b"hello world")
        with store.open("uploads/u1/000000") as handle:
            assert handle.read() == b"hello world"
        assert store.exists("uploads/u1/000000")
        assert store.size("uploads/u1/000000") == 11

        store.put("uploads/u1/000000", b"replaced")
        with store.open("uploads/u1/000000") as handle:
            assert handle.read() == b"replaced"


def test_put_stream_returns_the_size_and_accepts_any_iterable():
    directory, store = storage()
    with directory:
        assert store.put_stream("f/a", (bytes([i]) * 1000 for i in range(5))) == 5000
        assert store.size("f/a") == 5000
        with store.open("f/a") as handle:
            assert handle.read()[999:1001] == b"\x00\x01"

        assert store.put_stream("f/empty", []) == 0
        assert store.size("f/empty") == 0


def test_a_failed_write_leaves_the_old_object_and_no_temporary_file():
    directory, store = storage()
    with directory:
        store.put("f/a", b"original")

        def broken():
            yield b"partial"
            raise RuntimeError("the connection dropped")

        with pytest.raises(RuntimeError):
            store.put_stream("f/a", broken())

        with store.open("f/a") as handle:
            assert handle.read() == b"original"
        assert [path.name for path in (store.root / "f").iterdir()] == ["a"]

        with pytest.raises(RuntimeError):
            store.put_stream("f/new", broken())
        assert not store.exists("f/new")
        assert [path.name for path in (store.root / "f").iterdir()] == ["a"]


def test_reading_something_that_is_not_there():
    directory, store = storage()
    with directory:
        store.put("a/b", b"x")
        calls = (
            lambda: store.open("a/missing"),
            lambda: store.size("a/missing"),
            lambda: store.open("a"),
            lambda: store.size("a"),
        )
        for call in calls:
            with pytest.raises(ObjectNotFound):
                call()
        # A folder is not an object.
        assert store.exists("a/missing") is False
        assert store.exists("a") is False


def test_local_file_gives_a_real_path_for_the_loader():
    directory, store = storage()
    with directory:
        store.put("datasets/d1/f1", b"a,b\n1,2\n")
        with store.local_file("datasets/d1/f1") as path:
            assert Path(path).read_bytes() == b"a,b\n1,2\n"

        with pytest.raises(ObjectNotFound):
            with store.local_file("datasets/d1/nope"):
                pass


# ---------------------------------------------------------------- deleting and listing
def test_delete_is_idempotent_and_only_removes_one_object():
    directory, store = storage()
    with directory:
        store.put("a/1", b"1")
        store.put("a/2", b"2")
        store.delete("a/1")
        store.delete("a/1")
        store.delete("nothing/here")
        assert store.keys("a") == ["a/2"]


def test_delete_prefix_removes_a_whole_folder_and_counts_files():
    directory, store = storage()
    with directory:
        for number in range(4):
            store.put(f"uploads/u1/{number:06d}", b"x")
        store.put("uploads/u2/000000", b"y")
        assert store.delete_prefix("uploads/u1") == 4
        assert store.delete_prefix("uploads/u1") == 0
        assert store.keys("uploads") == ["uploads/u2/000000"]
        # A file is not a folder.
        assert store.delete_prefix("uploads/u1/000000") == 0


def test_keys_lists_everything_under_a_prefix_sorted():
    directory, store = storage()
    with directory:
        for key in ("d/b/2", "d/a/1", "d/a/0", "other/x"):
            store.put(key, b".")
        assert store.keys("d") == ["d/a/0", "d/a/1", "d/b/2"]
        assert store.keys("d/a") == ["d/a/0", "d/a/1"]
        assert store.keys("nope") == []


def test_temporary_files_are_never_listed_and_stale_ones_are_purged():
    directory, store = storage()
    with directory:
        store.put("a/real", b"x")
        stale = store.root / "a" / f"{TEMP_PREFIX}old"
        fresh = store.root / "a" / f"{TEMP_PREFIX}new"
        stale.write_bytes(b"x")
        fresh.write_bytes(b"x")
        old_time = time.time() - 7200
        os.utime(stale, (old_time, old_time))

        assert store.keys("a") == ["a/real"]
        assert store.purge_temporary(older_than_seconds=3600) == 1
        assert not stale.exists() and fresh.exists()
        assert store.exists("a/real")


def test_the_storage_error_hierarchy():
    assert issubclass(InvalidKey, StorageError)
    assert issubclass(ObjectNotFound, StorageError)