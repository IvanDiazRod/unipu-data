# 0001. One repository; Python 3.12, FastAPI, PostgreSQL, Valkey, nginx

Status: Accepted
Date: 2026-11-18

## Context
One student builds the whole platform in 36 weeks (SRS section 1). The SRS recommends React with TypeScript,
FastAPI, PostgreSQL, a Celery queue with Redis, and object storage. Data work is done with pandas, and the profiling,
permission, account and loading logic already exists as Python packages.

## Decision
A single repository: `backend/` (API, worker and domain logic), `frontend/` (React, added with the web app),
`deploy/` (nginx and server files), `docs/`. Python 3.12, FastAPI, PostgreSQL 16, Valkey 8 (ADR 0003), nginx.
Everything starts with `docker compose up` (NFR-14). Configuration comes only from environment variables (NFR-8).

## Consequences
One pull request can change the API and the web app together, and one CI run checks both. The stack matches the
SRS except for the licence-driven changes in ADR 0003 and 0004. Python 3.12 is the floor because the code uses it.
