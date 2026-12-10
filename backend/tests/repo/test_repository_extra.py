"""Extra repository checks that complement test_repository.py: what a first deployment must refuse, nginx address
spoofing, a scan for committed credentials, unique test names, and scripts/init_env.py."""

import importlib.util
import os
import re
import tempfile
import tomllib

from pathlib import Path

from app import __version__

from app.core.settings import Settings, SettingsError

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def parse_env(text: str) -> dict[str, str]:
    """Parse environment values using Docker Compose inline-comment rules."""
    values = {}

    for line in text.splitlines():
        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        name, _, rest = line.partition("=")

        # Compose removes leading whitespace before checking inline comments.
        rest = rest.lstrip()

        if " #" in rest:
            rest = rest.split(" #", 1)[0]

        values[name.strip()] = rest.strip()

    return values


def substitute(text: str, env: dict[str, str]) -> str:
    """${VAR}, ${VAR:-default} and ${VAR:?message} as Compose resolves them."""

    def replace(match):
        name = match.group(1)
        operator = match.group(2)
        argument = match.group(3) or ""

        value = env.get(name, "")

        if value == "" and operator == "-":
            return argument

        if value == "" and operator == "?":
            raise AssertionError(f"compose would stop here: {argument}")

        return value

    pattern = r"\$\{([A-Z_][A-Z0-9_]*)(?::([-?])([^}]*))?\}"

    return re.sub(pattern, replace, text)


COMPOSE = yaml.safe_load(read("docker-compose.yml"))

ENV_EXAMPLE = read(".env.example")
ENV = parse_env(ENV_EXAMPLE)

SERVICES = COMPOSE["services"]


def settings_environment(env: dict[str, str]) -> dict[str, str]:
    """The environment the API container gets: the .env file plus what docker-compose.yml adds."""
    result = dict(env)

    for key, value in SERVICES["api"]["environment"].items():
        result[key] = substitute(str(value), env)

    return result


# ---------------------------------------------------------------- what a first deployment must refuse

def test_copying_env_example_to_production_unchanged_is_refused():
    env = settings_environment(ENV)

    env.update(
        {
            "ENV": "production",
            "PUBLIC_BASE_URL": "https://data.unipu.hr",
            "COOKIE_SECURE": "true",
            "GOOGLE_CLIENT_ID": "id",
            "GOOGLE_CLIENT_SECRET": "a-real-looking-value",
        }
    )

    with pytest.raises(SettingsError) as error:
        Settings.from_env(env)

    assert any("placeholder" in p for p in error.value.problems)


def test_compose_database_url_uses_the_same_credentials_as_postgres():
    api_url = SERVICES["api"]["environment"]["DATABASE_URL"]

    for variable in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        assert f"${{{variable}}}" in api_url
        assert SERVICES["postgres"]["environment"][variable].startswith(
            f"${{{variable}"
        )


def test_the_queue_is_valkey_not_redis():
    assert SERVICES["valkey"]["image"].startswith("valkey/valkey:")  # ADR 0003


# ---------------------------------------------------------------- nginx

def test_nginx_overwrites_forwarding_headers_so_clients_cannot_spoof_their_address():
    nginx = read("deploy/nginx/nginx.conf")

    assert "proxy_set_header X-Forwarded-For $remote_addr;" in nginx

    # $proxy_add_x_forwarded_for must not appear in active configuration.
    without_comments = re.sub(r"#.*", "", nginx)

    assert "$proxy_add_x_forwarded_for" not in without_comments


# ---------------------------------------------------------------- project files agree

def test_pyproject_matches_the_code():
    data = tomllib.loads(
        (BACKEND / "pyproject.toml").read_text(encoding="utf-8")
    )

    assert data["project"]["version"] == __version__

    extras = data["project"]["optional-dependencies"]

    assert any(d.startswith("fastapi") for d in extras["api"])
    assert any(d.startswith("uvicorn") for d in extras["api"])

    for needed in ("pytest", "pytest-cov", "httpx", "pyyaml", "scipy"):
        assert any(d.startswith(needed) for d in extras["dev"]), needed

    assert data["project"]["requires-python"] == ">=3.12"

    assert any(
        "slow" in marker
        for marker in data["tool"]["pytest"]["ini_options"]["markers"]
    )


def test_test_module_names_are_unique_because_pytest_imports_them_by_name():
    names = [
        p.name
        for p in (BACKEND / "tests").rglob("test_*.py")
    ]

    assert len(names) == len(set(names)), sorted(
        n for n in set(names) if names.count(n) > 1
    )


def test_makefile_recipes_use_tabs():
    for line in read("Makefile").splitlines():
        assert (
            not re.match(r"^ {2,}\S", line)
            or line.lstrip().startswith("#")
        ), f"recipe indented with spaces: {line!r}"


def test_the_workflows_are_valid_yaml_with_read_only_permissions():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))

        assert workflow["permissions"] == {"contents": "read"}, path.name
        assert workflow["jobs"], path.name


# ---------------------------------------------------------------- nothing sensitive in the repository

SECRET_PATTERNS = {
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "AWS access key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "GitHub token": re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    "Slack token": re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    "Google API key": re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    "Google OAuth secret": re.compile(r"GOCSPX-[A-Za-z0-9_-]{20,}"),
}

TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".yml",
    ".yaml",
    ".toml",
    ".conf",
    ".html",
    ".css",
    ".example",
    ".txt",
    ".cfg",
    ".json",
    "",
}


def test_no_credentials_are_committed():
    found = []

    for path in ROOT.rglob("*"):
        if (
            not path.is_file()
            or "__pycache__" in path.parts
            or ".git" in path.parts
        ):
            continue

        if (
            path.suffix not in TEXT_SUFFIXES
            or path.name == "test_repository_extra.py"
        ):
            continue

        text = path.read_text(encoding="utf-8", errors="ignore")

        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                found.append(f"{label} in {path.relative_to(ROOT)}")

    assert not found, found


def test_there_is_no_env_file_in_the_repository_tree():
    assert not (ROOT / ".env").exists(), (
        ".env holds secrets: it must never be part of the repository"
    )


# ---------------------------------------------------------------- scripts/init_env.py

def load_init_env():
    spec = importlib.util.spec_from_file_location(
        "init_env",
        ROOT / "scripts/init_env.py",
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def test_init_env_replaces_only_the_placeholder_secrets():
    rendered = load_init_env().render_env(ENV_EXAMPLE)
    env = parse_env(rendered)

    assert (
        env["SESSION_SECRET"] != ENV["SESSION_SECRET"]
        and len(env["SESSION_SECRET"]) >= 32
    )

    assert (
        env["POSTGRES_PASSWORD"] != ENV["POSTGRES_PASSWORD"]
        and len(env["POSTGRES_PASSWORD"]) >= 20
    )

    assert not any(
        value.lower().startswith("change-me")
        for value in env.values()
    )

    unchanged = {
        key: value
        for key, value in ENV.items()
        if key not in ("SESSION_SECRET", "POSTGRES_PASSWORD")
    }

    assert {
        key: value for key, value in env.items() if key in unchanged
    } == unchanged

    assert rendered.endswith("\n")
    assert rendered.count("\n") == ENV_EXAMPLE.count("\n")


def test_init_env_secrets_differ_every_time_and_the_result_is_valid_settings():
    module = load_init_env()

    first = parse_env(module.render_env(ENV_EXAMPLE))
    second = parse_env(module.render_env(ENV_EXAMPLE))

    assert first["SESSION_SECRET"] != second["SESSION_SECRET"]

    assert (
        Settings.from_env(settings_environment(first)).session_secret
        == first["SESSION_SECRET"]
    )


def test_init_env_keeps_values_that_are_not_placeholders():
    rendered = load_init_env().render_env(
        "SESSION_SECRET=my-own-value-that-is-fine\n"
        "POSTGRES_PASSWORD=change-me   # note\n"
    )

    assert "SESSION_SECRET=my-own-value-that-is-fine" in rendered
    assert "change-me" not in rendered


def test_init_env_never_overwrites_an_existing_file_without_force():
    module = load_init_env()

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)

        (root / ".env.example").write_text(
            ENV_EXAMPLE,
            encoding="utf-8",
        )

        (root / ".env").write_text(
            "MINE=1\n",
            encoding="utf-8",
        )

        assert module.main([], root=root) == 0

        assert (
            (root / ".env").read_text(encoding="utf-8")
            == "MINE=1\n"
        )

        assert module.main(["--force"], root=root) == 0

        created = (root / ".env").read_text(encoding="utf-8")

        assert "SESSION_SECRET=" in created
        assert "MINE" not in created

        # POSIX systems support the 0600 permission bits. On Windows,
        # chmod() does not set these POSIX permission bits, so this
        # assertion is only meaningful on POSIX.
        if os.name == "posix":
            assert oct(
                (root / ".env").stat().st_mode & 0o777
            ) == "0o600"

    assert not (ROOT / ".env").exists()  # the real repository was not touched


# ---------------------------------------------------------------- the database layer's infrastructure

def test_ci_runs_the_database_and_queue_tests_against_the_same_images_as_compose():
    workflow = yaml.safe_load(read(".github/workflows/ci.yml"))
    job = workflow["jobs"]["backend"]

    assert (
        job["services"]["postgres"]["image"]
        == SERVICES["postgres"]["image"]
    )

    assert (
        job["services"]["valkey"]["image"]
        == SERVICES["valkey"]["image"]
    )

    assert job["env"]["TEST_DATABASE_URL"].startswith(
        "postgresql+psycopg://"
    )

    assert job["env"]["TEST_VALKEY_URL"].startswith("redis://")

    for name in ("postgres", "valkey"):
        assert (
            "--health-cmd" in job["services"][name]["options"]
        ), name  # the tests wait for a healthy service


def test_the_docker_image_installs_the_postgresql_driver():
    dockerfile = read("backend/Dockerfile")

    assert '".[api,db]"' in dockerfile
    assert "unipu-data-backend[api,db]" in dockerfile


def test_the_driver_is_imported_only_inside_the_database_package():
    import ast

    for path in (BACKEND / "app").rglob("*.py"):
        if path.relative_to(BACKEND / "app").parts[0] == "db":
            continue

        source = path.read_text(encoding="utf-8")

        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]

            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]

            else:
                names = []

            assert not any(
                name.split(".")[0] == "psycopg"
                for name in names
            ), f"{path.relative_to(BACKEND)} imports the driver"


def test_the_stack_applies_migrations_on_start_and_the_ci_checks_readiness_inside_it():
    assert parse_env(ENV_EXAMPLE)["AUTO_MIGRATE"] == "true"

    workflow = yaml.safe_load(read(".github/workflows/ci.yml"))

    stack = " ".join(
        str(step.get("run", ""))
        for step in workflow["jobs"]["stack"]["steps"]
    )

    assert "/readyz" in stack
    assert "docker compose exec" in stack


def test_the_deployment_settings_include_the_migration_switch():
    settings = Settings.from_env(settings_environment(ENV))

    assert settings.auto_migrate is True


# ---------------------------------------------------------------- uploads

def test_nginx_accepts_a_request_body_at_least_as_big_as_the_largest_upload_chunk():
    import re as _re

    nginx = read("deploy/nginx/nginx.conf")

    limit = _re.search(
        r"client_max_body_size\s*(\d+)([km]?)\s*;",
        nginx,
        _re.IGNORECASE,
    )

    assert limit is not None, "client_max_body_size directive not found"

    size = int(limit.group(1)) * {
        "": 1,
        "k": 1024,
        "m": 1024 ** 2,
    }[limit.group(2).lower()]

    biggest_chunk_mb = 16

    assert (
        Settings.from_env(
            {
                **settings_environment(ENV),
                "UPLOAD_CHUNK_MB": str(biggest_chunk_mb),
            }
        ).upload_chunk_mb
        == 16
    )

    with pytest.raises(SettingsError):
        Settings.from_env(
            {
                **settings_environment(ENV),
                "UPLOAD_CHUNK_MB": "17",
            }
        )

    assert size >= biggest_chunk_mb * 1024 ** 2, (
        "nginx would refuse the biggest allowed upload chunk"
    )


def test_the_default_chunk_fits_in_what_nginx_accepts():
    assert Settings.from_env(
        settings_environment(ENV)
    ).upload_chunk_mb == 8