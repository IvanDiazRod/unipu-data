# 0004. Where uploaded files are stored

Status: Proposed (the spike is still to be done)
Date: 2026-11-18

## Context
The SRS recommends MinIO. When the project plan was written (October 2026) a web search found that MinIO Community
Edition is distributed only as source and that its repository had been archived. Re-check this before relying on it.
Candidates: SeaweedFS, Garage, or plain files on a volume behind a small storage interface.

## Decision
Until the spike is done, `STORAGE_BACKEND=filesystem` writes under `STORAGE_PATH` (a Docker volume), behind an interface
that an S3-compatible backend can implement without touching the callers. Signed URLs for downloads (FR-2.5, at most
15 minutes) are produced by the API in either case.

## Consequences
A working system exists from the first sprint and the choice stays open. The filesystem backend does not scale to
several servers; for one VPS (SRS section 7) it is enough. Backups must include the volume (NFR-10).
