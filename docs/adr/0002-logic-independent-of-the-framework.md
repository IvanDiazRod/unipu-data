# 0002. Domain logic is plain Python, separate from the web framework

Status: Accepted
Date: 2026-11-18

## Context
The rules that matter most (who may see a dataset, who may become an administrator, what a file contains, which type a
column has) must be tested exhaustively, and they change less often than the web and database layers.

## Decision
`app/profiling`, `app/permissions`, `app/accounts` and `app/ingest` depend only on pandas, numpy and openpyxl: no
FastAPI, no SQLAlchemy, no Celery. They receive plain data (a snapshot of a user, a dataset, a file path) and return plain
results or raise their own exceptions, which carry an HTTP status and an error body (SRS section 11). The code
around them (`app/main.py`, later the database and the worker) is thin adapters. Settings, logging, error bodies and
health checks (`app/core`) follow the same rule.

## Consequences
The whole logic runs in a test suite without a database, a queue or a server, which makes the exhaustive and mutation
tests possible. The price is an adapter layer to write: for example a SQL `UserStore` for `RoleService`, whose
transaction must lock the administrators' rows (see `backend/README.md`).
