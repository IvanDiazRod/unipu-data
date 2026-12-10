"""Storage abstraction and safe local-filesystem implementation (ADR 0004).

Callers address objects with opaque, validated keys such as
``uploads/<upload-id>/000003`` or ``datasets/<dataset-id>/<file-id>``. They
never receive storage paths except through ``local_file`` for libraries that
require a filesystem path.

The filesystem implementation provides atomic replacement, hides temporary
files from listings, and checks existing path components for symlinks so a
key cannot escape the configured storage root. Missing directories are not
resolved in advance: this avoids path-resolution races when several uploads
create the same directory concurrently.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import BinaryIO, Protocol

_SEGMENT = r"[a-z0-9][a-z0-9_.-]{0,63}"
KEY_PATTERN = re.compile(rf"{_SEGMENT}(?:/{_SEGMENT}){{0,5}}")
TEMP_PREFIX = ".tmp-"
READ_BLOCK = 1 << 20


class StorageError(Exception):
    """Base class for storage-specific errors."""


class InvalidKey(StorageError):
    """Raised when a key is malformed or resolves outside the storage root."""


class ObjectNotFound(StorageError):
    """Raised when an object does not exist or the key refers to a directory."""


def check_key(key: str) -> str:
    """Validate and return a relative, slash-separated storage key."""
    if not isinstance(key, str) or KEY_PATTERN.fullmatch(key) is None or ".." in key:
        raise InvalidKey(
            "a storage key is lower-case segments separated by /, "
            "with no .., no leading dot and at most 6 levels"
        )
    return key


class Storage(Protocol):
    """Operations required by upload and dataset services."""

    def put(self, key: str, data: bytes) -> None: ...

    def put_stream(self, key: str, chunks: Iterable[bytes]) -> int: ...

    def open(self, key: str) -> BinaryIO: ...

    def exists(self, key: str) -> bool: ...

    def size(self, key: str) -> int: ...

    def delete(self, key: str) -> None: ...

    def delete_prefix(self, prefix: str) -> int: ...

    def keys(self, prefix: str) -> list[str]: ...

    def local_file(self, key: str) -> AbstractContextManager[Path]: ...


class FilesystemStorage:
    """Store objects under ``root`` without exposing paths to normal callers."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        # Do not create the directory here: construction must have no side effects.
        self.root = Path(root)

    @staticmethod
    def _is_within_root(path: Path, root: Path) -> bool:
        """Return whether path is equal to or below root."""
        try:
            path.relative_to(root)
        except ValueError:
            return False
        return True

    def _path(self, key: str) -> Path:
        """Resolve existing path components and append missing ones lexically.

        Resolving the complete, possibly non-existent target on every call can
        race with concurrent ``mkdir`` operations on Windows. Resolving only
        components that already exist keeps the symlink containment check while
        avoiding that race for concurrently-created upload directories.
        """
        check_key(key)
        root = self.root.resolve()
        current = root
        parts = key.split("/")

        for index, part in enumerate(parts):
            candidate = current / part

            # ``exists`` is false for a dangling symlink, so check both.
            if not candidate.exists() and not candidate.is_symlink():
                current = candidate.joinpath(*parts[index + 1 :])
                break

            try:
                resolved = candidate.resolve(strict=True)
            except FileNotFoundError:
                # A dangling symlink is not a valid storage location. A normal
                # component disappearing during a concurrent operation is a
                # missing path and can safely be handled lexically.
                if candidate.is_symlink():
                    raise InvalidKey("the key traverses a broken symbolic link") from None
                current = candidate.joinpath(*parts[index + 1 :])
                break

            if not self._is_within_root(resolved, root):
                raise InvalidKey("the key leaves the storage root")

            current = resolved

        # A symlink may point directly back to the root. Keys must identify an
        # object or a subdirectory, never the storage root itself.
        if current == root or not self._is_within_root(current, root):
            raise InvalidKey("the key leaves the storage root")

        return current

    @staticmethod
    def _regular_file(path: Path, key: str) -> tuple[Path, os.stat_result]:
        """Return a regular file and its stat result, otherwise ObjectNotFound."""
        try:
            details = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            raise ObjectNotFound(key) from None

        if not stat.S_ISREG(details.st_mode):
            raise ObjectNotFound(key)

        return path, details

    # ------------------------------------------------------------------ writing
    def put_stream(self, key: str, chunks: Iterable[bytes]) -> int:
        """Atomically store an iterable of byte blocks and return its byte count."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / f"{TEMP_PREFIX}{uuid.uuid4().hex}"
        written = 0

        try:
            with temporary.open("wb") as handle:
                for block in chunks:
                    if not isinstance(block, bytes):
                        raise TypeError("storage chunks must be bytes")
                    handle.write(block)
                    written += len(block)
                handle.flush()
                os.fsync(handle.fileno())

            # The temporary file is in the same directory, so replacement is
            # atomic on the same filesystem.
            os.replace(temporary, path)
        except BaseException:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # Preserve the original write/iterator exception. A leftover
                # temporary file is removed by purge_temporary().
                pass
            raise

        return written

    def put(self, key: str, data: bytes) -> None:
        """Store one bytes object atomically."""
        if not isinstance(data, bytes):
            raise TypeError("storage data must be bytes")
        self.put_stream(key, (data,))

    # ------------------------------------------------------------------ reading
    def open(self, key: str) -> BinaryIO:
        """Open a stored regular file for binary reading."""
        path = self._path(key)
        self._regular_file(path, key)

        try:
            return path.open("rb")
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            raise ObjectNotFound(key) from None
        except PermissionError:
            # On Windows, attempting to open a directory can raise
            # PermissionError rather than IsADirectoryError. Preserve a real
            # permission failure for an existing regular file.
            try:
                details = path.stat()
            except (FileNotFoundError, NotADirectoryError):
                raise ObjectNotFound(key) from None
            if not stat.S_ISREG(details.st_mode):
                raise ObjectNotFound(key) from None
            raise

    def exists(self, key: str) -> bool:
        """Return True only when key identifies a regular file."""
        path = self._path(key)
        try:
            details = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return False
        return stat.S_ISREG(details.st_mode)

    def size(self, key: str) -> int:
        """Return the byte size of a stored regular file."""
        path, details = self._regular_file(self._path(key), key)
        return details.st_size

    @contextmanager
    def local_file(self, key: str) -> Iterator[Path]:
        """Yield the stored path for readers that require a filesystem filename.

        The caller must not modify the returned file. The context manager does
        not open a second handle; it scopes the API contract for the path.
        """
        path, _ = self._regular_file(self._path(key), key)
        yield path

    # ---------------------------------------------------------- deleting/listing
    def delete(self, key: str) -> None:
        """Delete one object. Deleting a missing object is harmless."""
        self._path(key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> int:
        """Delete a directory prefix and return the number of stored objects."""
        folder = self._path(prefix)
        if not folder.is_dir():
            return 0

        count = sum(
            1
            for path in folder.rglob("*")
            if path.is_file() and not path.is_symlink() and not path.name.startswith(TEMP_PREFIX)
        )
        shutil.rmtree(folder, ignore_errors=True)
        return count

    def keys(self, prefix: str) -> list[str]:
        """List regular objects below prefix, sorted by their storage key."""
        folder = self._path(prefix)
        if not folder.is_dir():
            return []

        root = self.root.resolve()
        return sorted(
            path.relative_to(root).as_posix()
            for path in folder.rglob("*")
            if path.is_file() and not path.is_symlink() and not path.name.startswith(TEMP_PREFIX)
        )

    def purge_temporary(self, older_than_seconds: float = 3600.0) -> int:
        """Remove stale temporary files left by interrupted writes."""
        root = self.root.resolve()
        if not root.is_dir():
            return 0

        cutoff = time.time() - older_than_seconds
        removed = 0

        for path in root.rglob(f"{TEMP_PREFIX}*"):
            if path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_mtime <= cutoff:
                path.unlink(missing_ok=True)
                removed += 1

        return removed