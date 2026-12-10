# UNIPU Data

A platform where members of the Juraj Dobrila University of Pula (unipu.hr) can upload, profile, share and
visualise datasets, a Kaggle-like space for the university. The specification is the SRS of 8 October 2026;
the build plan is in `docs/` and in the project plan document.

## Run it

```
python scripts/init_env.py        # creates .env with random secrets (once)
docker compose up --build         # then open http://localhost:8080
```

You get PostgreSQL, Valkey, the API behind nginx, a placeholder home page, the API documentation at
`/api/docs` and the service status at `/healthz`. `make help` lists shortcuts. Only nginx is published on your
machine (`HTTP_PORT`, default 8080).

Tests, without Docker:

```
cd backend
pip install -e ".[api,dev]"
pytest                                  # fast suite
pytest -m "slow or not slow" -s         # also the performance checks
```

## What is in the repository

```
backend/              Python 3.12 backend (see backend/README.md)
  app/profiling/        column types, statistics, chart data, correlation, quality score      (F14-F18)
  app/permissions/      who may see or change a dataset                                        (F02, F04)
  app/accounts/         role changes, quotas by role, the last-admin rule, URL handles           (F03)
  app/ingest/           CSV / TSV / Excel / JSON loading, encodings, sampling                  (F06)
  app/auth/             Google sign-in (OIDC + PKCE), sessions, cookies, CSRF check, who may sign in (F01) (ADR 0007)
  app/api/              the sign-in endpoints and the `current_user` dependency (FastAPI adapters)
  app/uploads/          chunked, resumable uploads that end in a version; the storage interface (F06, F26) (ADR 0008)
  app/db/               SQL migrations, users/datasets/audit repositories, the SQL user store       (ADR 0006)
  app/core/             settings, JSON logging, error bodies, health checks, Valkey ping
  app/main.py           FastAPI application (/healthz, /readyz, /api/v1/meta, /api/docs)
  tests/                the test suites, one folder per package
deploy/nginx/         reverse proxy and the placeholder page
docs/adr/             architecture decision records
scripts/init_env.py   creates .env
docker-compose.yml    the stack
.github/              CI, issue forms, pull request template
```

The domain packages are plain Python with no web, database or queue framework (`docs/adr/0002-logic-independent-of-the-framework.md`),
so they are tested on their own. The API and the database layer are thin adapters around them.

## Status

| Done and tested | Written but not run where it was written | Not started |
|---|---|---|
| profiling, permissions, accounts, file loading, settings, logging, error bodies, health checks, SQL migrations and repositories (on SQLite), repository consistency checks | everything on PostgreSQL (`tests/db` runs there in CI), the FastAPI wiring (`tests/api` runs in CI), the Dockerfile, `docker-compose.yml`, nginx, the CI workflow | Google sign-in, upload endpoints and the tables behind them, the worker, the web app |

"Not run" means the environment where this was written had no FastAPI, no Docker and no PostgreSQL. The consistency tests
(`backend/tests/repo`) check that ports, variable names, versions and dependencies agree across these files,
and the CI workflow starts the whole stack and calls it, so the first push shows whether they work.

## Configuration

Everything comes from environment variables, listed and explained in `.env.example`. A wrong or missing value stops
the API at start-up with a message that lists every problem. In production the API also refuses an insecure setup
(http, insecure cookies, placeholder secrets). Secrets are never written to the logs.

See `CONTRIBUTING.md` for how to work on it.
