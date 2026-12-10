# 0005. Configuration from the environment, checked at start-up

Status: Accepted
Date: 2026-11-19

## Context
NFR-8 forbids secrets in the repository. A mistyped value that is found at the first request is found by a user;
found at start-up it is found by whoever deploys.

## Decision
`backend/app/core/settings.py` reads environment variables into one immutable `Settings` object and validates all of them
at once, reporting every problem together. Production adds rules: https, secure cookies, no placeholder secrets and
Google credentials present. Secrets are masked in `repr`, in the logs and in error messages. `.env.example` documents every
variable, tests keep it in step with the code, and `scripts/init_env.py` fills the secrets with random values. The settings
are plain standard library, so the rules can be tested without installing the web stack.

## Consequences
Adding a setting means touching the code, `.env.example` and, if the containers need it, `docker-compose.yml`; the
repository tests fail if one is forgotten. A settings library (pydantic-settings) would do the same with one more
dependency; it can replace the module later without changing what the rest of the code sees.
