"""What the API shows about versions and files: nothing internal."""
from datetime import UTC, datetime

from app.db.versions import FileRecord, VersionRecord
from app.uploads.views import file_json, version_json

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
FILE = FileRecord("f1", "v1", "people.csv", "csv", 1234, "a" * 64, "datasets/d1/f1", NOW)
VERSION = VersionRecord("v1", "d1", 3, "owner-id", NOW, "added a row", 1234, "pending")


def test_a_file_is_described_without_its_storage_key():
    shown = file_json(FILE)
    assert shown == {"id": "f1", "filename": "people.csv", "kind": "csv", "size_bytes": 1234, "sha256": "a" * 64,
                     "created_at": "2027-03-01T12:00:00+00:00"}
    assert "storage_key" not in shown and "datasets/d1" not in str(shown)


def test_a_version_lists_its_files_when_given_them():
    shown = version_json(VERSION, [FILE])
    assert shown["number"] == 3 and shown["note"] == "added a row" and shown["profile_status"] == "pending"
    assert shown["files"] == [file_json(FILE)] and "created_by" not in shown and "owner-id" not in str(shown)
    assert "files" not in version_json(VERSION)
