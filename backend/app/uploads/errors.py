"""Errors of the upload flow, in the SRS error format (section 11)."""
from __future__ import annotations

from app.accounts import AccountError


class QuotaExceeded(AccountError):
    status_code, code = 413, "quota_exceeded"
    message = "This file does not fit in your storage quota."


class FileTooLarge(AccountError):
    status_code, code = 413, "file_too_large"
    message = "This file is larger than the limit for one file."


class TooManyUploads(AccountError):
    status_code, code = 429, "too_many_uploads"
    message = "You have too many unfinished uploads. Finish or cancel some first."


class UploadClosed(AccountError):
    status_code, code = 409, "upload_closed"
    message = "This upload is no longer open."


class UploadExpired(AccountError):
    status_code, code = 410, "upload_expired"
    message = "This upload expired. Start it again."


class UploadIncomplete(AccountError):
    status_code, code = 409, "upload_incomplete"
    message = "Not all the chunks of this file have been uploaded."


class InvalidChunk(AccountError):
    status_code, code = 422, "invalid_chunk"
    message = "This chunk has the wrong number or size."


class ChunkChecksumMismatch(AccountError):
    status_code, code = 422, "chunk_checksum_mismatch"
    message = "The chunk arrived damaged: its checksum does not match."


class InvalidUpload(AccountError):
    status_code, code = 422, "invalid_upload"
    message = "The upload request is not valid."


class StoredDataChanged(AccountError):
    status_code, code = 409, "stored_data_changed"
    message = "The stored data of an upload changed while it was being assembled. Upload the file again."


class ChunkTooLarge(AccountError):
    status_code, code = 413, "chunk_too_large"
    message = "This chunk is larger than the chunk size."
