# Working on UNIPU Data

## Day to day
```
python scripts/init_env.py        # once: creates .env with random secrets
docker compose up --build         # http://localhost:8080
cd backend && pip install -e ".[api,dev]" && pytest
```
`make help` lists the shortcuts.

## Branches and pull requests
Short branches from `main`, one feature or fix each, named `f06-upload` or `fix-quota-rounding`. Open a pull request early;
`main` only receives pull requests that pass CI. The template asks for the acceptance criteria of the feature from the SRS.

## Definition of done
A feature is done when its acceptance criteria are tested, CI is green, any new setting is in `.env.example`, the docs and
(for architecture decisions) an ADR are updated, and the pull request says what could not be tested.

## Rules the tests enforce
* Every setting read in `app/core/settings.py` is in `.env.example`, and the example plus `docker-compose.yml` give a valid
  configuration.
* Every third-party package imported by `app/` is declared in `pyproject.toml`, so the Docker image cannot miss one.
* Secrets only in the environment: nothing sensitive in the compose file or the image, and logs mask secrets.
* Domain logic stays free of web, database and queue frameworks (ADR 0002).

## Testing
Domain logic: exhaustive tests that compare the result with an independent reference (NumPy, SciPy, a plain
re-implementation), and mutation checks for the important rules. API tests live in `tests/api` and need FastAPI
installed. Performance tests are marked `slow`: `pytest -m "slow or not slow" -s`.

## Rules that are easy to break
- **No secrets in the repository**, tests, logs or error messages. `.env` is ignored and a test scans for obvious secrets.
- **404, not 403, for what a user must not know exists** (`app/permissions`). Never add an endpoint that answers
  differently for "does not exist" and "exists but private".
- **The logic lives outside the web framework.** Rules go in `app/profiling`, `app/permissions`, `app/accounts`,
  `app/ingest` (plain Python, tested alone); endpoints only call them and translate the result.
- **Decisions go in `docs/adr/`.** A new dependency with a non-permissive licence, a change of storage, a change of
  how access is decided: write the ADR first.
- **Concurrency is designed, not hoped for.** If a rule counts something and then changes it (the last admin, a
  quota), it runs in one transaction that locks what it counted.
