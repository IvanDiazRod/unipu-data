# 0008. Chunked, resumable uploads over a storage interface

Status: Accepted
Date: 2026-11-19

## Context
The SRS asks for files up to 500 MB, chunked and resumable above 20 MB (FR-6.7), a refusal before any byte is sent when the file does not
fit the quota (FR-26.2), the file type decided by its content (FR-6.8), and an immutable new version for every later upload. ADR 0004 left
the storage engine open and asked for an interface with a file system implementation behind it.

## Decision
- One mechanism for every size: the client declares the file name and size, and the server reserves that many bytes from the owner's
  quota in the same step; the file is then sent in chunks of exactly 8 MiB (the last one is what is left), in any order, each retry harmless,
  and `GET` tells which chunks arrived so an interrupted upload resumes.
- Chunks are stored under a key that contains their SHA-256 and are never overwritten, and the full hash of every chunk is checked again when
  the file is put together, so a late retry cannot corrupt a file being assembled.
- The first chunk is inspected as soon as it arrives (a program renamed `.csv` is refused before the rest is sent); the finished file is checked
  in full by content before the version exists. A file that is not a dataset is cancelled and its quota refunded; the other files of the same
  request stay open.
- Finishing turns one or more finished uploads into the next immutable version, and the version number is allocated under a unique constraint.
- A session's bytes are refunded exactly once: the status change and the refund are one step, so aborting, expiring and a failed finish cannot
  refund twice, and a test with random operations checks that what is counted as used always equals what is reserved plus what is stored.
- The storage is a small interface (`put`, `put_stream`, `open`, `delete`, `delete_prefix`, `keys`, `local_file`) with a file system
  implementation: atomic writes, keys that cannot leave the root, nothing created until the first write.

## Consequences
Putting a file together happens inside the request that finishes the version; with the local disk a 200 MB file took under a second to assemble,
hash and check, and the work is streamed so memory does not grow. A remote object store will be slower and may call for moving that step to the
worker. Unfinished uploads must be cleaned up by a periodic job (`UploadService.expire`, written and tested, not scheduled yet). The limits that the
SRS does not state (24 hours for a session, 10 open sessions, 20 files per version) are constants to confirm.
