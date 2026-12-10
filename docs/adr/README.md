# Architecture decision records

One short file per decision that is hard to undo (`NNNN-title.md`, copy `0000-template.md`). A decision is
written down when it is made, with the reason, so it is not made again by accident. Status: Proposed, Accepted,
Superseded by NNNN.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-monorepo-and-stack.md) | One repository; Python 3.12, FastAPI, PostgreSQL, Valkey, nginx | Accepted |
| [0002](0002-logic-independent-of-the-framework.md) | Domain logic is plain Python, separate from the web framework | Accepted |
| [0003](0003-valkey-instead-of-redis.md) | Valkey instead of Redis | Accepted |
| [0004](0004-object-storage.md) | Where uploaded files are stored (MinIO is no longer an option) | Proposed |
| [0005](0005-configuration-from-the-environment.md) | Configuration from the environment, checked at start-up | Accepted |
| [0006](0006-sql-first-data-layer.md) | SQL-first migrations and a portable data layer | Accepted |
| [0007](0007-google-sign-in-and-server-side-sessions.md) | Google sign-in with verified ID tokens and server-side sessions | Accepted |
| [0008](0008-chunked-uploads-over-a-storage-interface.md) | Chunked, resumable uploads over a storage interface | Accepted |

The other decisions of the project plan (OAuth client type, handle in the URL, dataset versions as full snapshots,
Parquet copy with DuckDB, error tracking, instructor quota) are recorded here as they are made.
