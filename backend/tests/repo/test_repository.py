"""The repository holds together: configuration, Docker, nginx, CI, dependencies and docs agree with each other.

These tests exist because the Docker stack and the CI workflow could not be executed where this code was written:
what cannot be run is at least checked for consistency (the same ports, names, variables and versions everywhere).
"""
import ast
import re
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

from app.core.settings import Settings

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
APP = BACKEND / "app"


def read(path) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def strip_comments(text: str, marker: str = "#") -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(marker))


# ---------------------------------------------------------------- .env.example
def env_names(text: str) -> tuple[set[str], set[str]]:
    """(names set in the file, names set or mentioned in a comment)."""
    active = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))
    anywhere = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))
    return active, anywhere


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


def substitute(value: str, env: dict[str, str]) -> str:
    """The `${VAR}`, `${VAR:-default}` and `${VAR:?error}` forms of docker compose."""
    def replace(match):
        name, operator, argument = match.group(1), match.group(2), match.group(3)
        current = env.get(name, "")
        if operator == ":-":
            return current or argument
        if operator == ":?":
            assert current, f"{name} is required: {argument}"
        return current
    return re.sub(r"\$\{([A-Z_][A-Z0-9_]*)(?:(:-|:\?)([^}]*))?\}", replace, value)


COMPOSE_ONLY = {"POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "HTTP_PORT"}      # used by compose, not by Settings


class Recorder(dict):
    """An environment that remembers which variables were read."""

    def __init__(self, *args):
        super().__init__(*args)
        self.seen: set[str] = set()

    def get(self, key, default=None):
        self.seen.add(key)
        return super().get(key, default)


VALID_ENV = {"SESSION_SECRET": "s" * 40, "DATABASE_URL": "postgresql+psycopg://u:p@h/db", "VALKEY_URL": "redis://v:6379/0"}


def test_every_setting_the_code_reads_is_in_env_example():
    recorder = Recorder(VALID_ENV)
    Settings.from_env(recorder)
    _, documented = env_names(read(".env.example"))
    missing = sorted(recorder.seen - documented - {"DATABASE_URL", "VALKEY_URL"})
    assert not missing, f"read by settings.py but not documented in .env.example: {missing}"
    assert {"DATABASE_URL", "VALKEY_URL"} <= documented                      # documented (as comments, built by compose)


def test_env_example_has_no_stale_variables():
    recorder = Recorder(VALID_ENV)
    Settings.from_env(recorder)
    active, _ = env_names(read(".env.example"))
    stale = sorted(active - recorder.seen - COMPOSE_ONLY)
    assert not stale, f"in .env.example but read by nothing: {stale}"


def test_env_example_contains_no_real_secrets():
    values = parse_env(read(".env.example"))
    for name in ("SESSION_SECRET", "POSTGRES_PASSWORD", "GOOGLE_CLIENT_SECRET", "SMTP_PASSWORD", "GOOGLE_CLIENT_ID"):
        assert values[name] == "" or values[name].startswith("change-me"), name


def test_env_example_is_safe_for_development_and_marks_the_production_rules():
    values = parse_env(read(".env.example"))
    assert values["ENV"] == "development" and values["COOKIE_SECURE"] == "false"
    assert int(values["SIGNED_URL_TTL_SECONDS"]) <= 900 and values["ALLOWED_DOMAINS"] == "unipu.hr"


# ---------------------------------------------------------------- docker-compose.yml
@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load(read("docker-compose.yml"))


def test_compose_services_and_dependencies(compose):
    services = compose["services"]
    assert set(services) == {"postgres", "valkey", "api", "nginx"}
    for name, service in services.items():
        for dependency in (service.get("depends_on") or {}):
            assert dependency in services, f"{name} depends on unknown service {dependency}"
        assert service.get("restart") == "unless-stopped", name
    assert services["api"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert services["nginx"]["depends_on"]["api"]["condition"] == "service_healthy"


def test_only_nginx_is_published_to_the_host(compose):
    for name, service in compose["services"].items():
        assert ("ports" in service) == (name == "nginx"), name


def test_images_are_pinned_to_a_tag(compose):
    for name, service in compose["services"].items():
        image = service["image"]
        assert ":" in image and not image.endswith(":latest"), f"{name}: {image}"


def test_services_that_others_wait_for_have_healthchecks(compose):
    for name in ("postgres", "valkey", "api"):
        assert compose["services"][name]["healthcheck"]["test"], name


def test_named_volumes_are_declared(compose):
    used = {v.split(":")[0] for s in compose["services"].values() for v in s.get("volumes", [])
            if not v.startswith(("./", "/"))}
    assert used and used <= set(compose["volumes"])


def test_the_build_context_exists_and_has_a_dockerfile(compose):
    context = ROOT / compose["services"]["api"]["build"]["context"]
    assert (context / "Dockerfile").is_file() and (context / "pyproject.toml").is_file()


def test_bind_mounted_files_exist(compose):
    for service in compose["services"].values():
        for volume in service.get("volumes", []):
            if volume.startswith("./"):
                assert (ROOT / volume.split(":")[0]).exists(), volume


def test_no_secret_is_written_literally_in_the_compose_file(compose):
    for name, service in compose["services"].items():
        for key, value in (service.get("environment") or {}).items():
            if re.search(r"(^|_)(PASSWORD|SECRET|TOKEN|KEY)(_|$)", key):
                assert str(value).startswith("${"), f"{name}.{key} must come from the environment"
    assert "change-me" not in read("docker-compose.yml")


def test_every_variable_the_compose_file_uses_is_in_env_example():
    used = set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)", read("docker-compose.yml")))
    _, documented = env_names(read(".env.example"))
    assert used and used <= documented, sorted(used - documented)


def api_environment(compose, dotenv):
    resolved = dict(dotenv)
    for key, value in compose["services"]["api"]["environment"].items():
        resolved[key] = substitute(str(value), dotenv)
    return resolved


def test_env_example_plus_compose_give_a_valid_configuration(compose):
    settings = Settings.from_env(api_environment(compose, parse_env(read(".env.example"))))
    assert settings.env == "development" and "@postgres:5432/" in settings.database_url
    assert settings.valkey_url == "redis://valkey:6379/0" and settings.allowed_domains == frozenset({"unipu.hr"})
    assert settings.admin_emails == frozenset()
    assert settings.google_client_id == ""


def test_a_file_made_by_init_env_gives_a_valid_configuration_too(compose):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import init_env
    finally:
        sys.path.pop(0)
    rendered = parse_env(init_env.render_env(read(".env.example")))
    settings = Settings.from_env(api_environment(compose, rendered))
    assert not settings.session_secret.startswith("change-me")
    assert rendered["POSTGRES_PASSWORD"] in api_environment(compose, rendered)["DATABASE_URL"]


# ---------------------------------------------------------------- Dockerfile
def test_dockerfile_basics():
    text = read("backend/Dockerfile")
    code = strip_comments(text)
    assert re.search(r"^FROM python:3\.12-slim AS builder", code, re.MULTILINE)
    assert "USER app" in code and "HEALTHCHECK" in code and "--no-index" in code
    assert not re.search(r"^ENV .*(PASSWORD|SECRET|TOKEN|KEY)", code, re.MULTILINE | re.IGNORECASE)
    assert ":latest" not in code
    assert code.index("USER app") > code.index("useradd"), "the user must exist before it is used"


def test_dockerfile_command_points_at_a_real_factory_and_the_ports_agree():
    code = strip_comments(read("backend/Dockerfile"))
    assert '"app.main:create_app"' in code and '"--factory"' in code
    assert re.search(r"^def create_app\(", (APP / "main.py").read_text(encoding="utf-8"), re.MULTILINE)
    port = re.search(r"EXPOSE (\d+)", code).group(1)
    assert f'"--port", "{port}"' in code
    nginx = strip_comments(read("deploy/nginx/nginx.conf"))
    assert f"server api:{port};" in nginx
    assert f"127.0.0.1:{port}/healthz" in code


def test_dockerignore_keeps_tests_and_secrets_out_of_the_image():
    lines = read("backend/.dockerignore").splitlines()
    assert "tests/" in lines and ".env" in lines and "**/__pycache__/" in lines


# ---------------------------------------------------------------- nginx
def test_nginx_configuration():
    text = read("deploy/nginx/nginx.conf")
    code = strip_comments(text)
    assert code.count("{") == code.count("}")
    assert "server_tokens off;" in code and "client_max_body_size" in code
    assert "location /api/" in code and "location = /healthz" in code and "try_files" in code
    assert "Content-Security-Policy" in code and "frame-ancestors 'none'" in code           # NFR-5
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in code                          # FR-24.4: never trust the client
    assert "$proxy_add_x_forwarded_for" not in code


def test_the_placeholder_page_respects_its_own_content_security_policy():
    page = read("deploy/nginx/html/index.html")
    assert (ROOT / "deploy/nginx/html/styles.css").is_file()
    assert "<script" not in page and " style=" not in page and "<style" not in page
    assert not re.search(r'(src|href)="https?://', page)


# ---------------------------------------------------------------- CI
@pytest.fixture(scope="module")
def workflow():
    return yaml.safe_load(read(".github/workflows/ci.yml"))


def test_ci_jobs(workflow):
    triggers = workflow.get("on") or workflow.get(True)                      # YAML reads the key `on` as true
    assert "pull_request" in triggers and triggers["push"]["branches"] == ["main"]
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"backend", "stack"}


def test_ci_uses_pinned_actions_and_the_same_python_everywhere(workflow):
    text = read(".github/workflows/ci.yml")
    for action in re.findall(r"uses: ([\w./-]+)@(\S+)", text):
        assert re.fullmatch(r"v\d+", action[1]), action
    pyproject = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    minimum = re.search(r"(\d+\.\d+)", pyproject["project"]["requires-python"]).group(1)
    steps = workflow["jobs"]["backend"]["steps"]
    python = next(s["with"]["python-version"] for s in steps if str(s.get("uses", "")).startswith("actions/setup-python"))
    assert str(python) == minimum
    stages = re.findall(r"^FROM python:(\S+?)(?: AS \w+)?$", read("backend/Dockerfile"), re.MULTILINE)
    assert len(stages) == 2 and all(stage == f"{minimum}-slim" for stage in stages), stages    # builder and final image


def test_ci_enforces_the_coverage_gate_and_smoke_tests_the_stack(workflow):
    backend = " ".join(str(s.get("run", "")) for s in workflow["jobs"]["backend"]["steps"])
    assert "--cov-fail-under=70" in backend and 'pip install -e ".[api,db,dev]"' in backend       # NFR-13
    stack = " ".join(str(s.get("run", "")) for s in workflow["jobs"]["stack"]["steps"])
    assert "docker compose up" in stack and "--wait" in stack
    assert "/healthz" in stack and "/api/v1/meta" in stack and "init_env.py" in stack
    always = [s for s in workflow["jobs"]["stack"]["steps"] if s.get("if") == "always()"]
    assert len(always) == 2                                                  # logs are shown and the stack is stopped, whatever happened


# ---------------------------------------------------------------- dependencies and layering
def third_party_imports(path: Path) -> set[str]:
    roots = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return {r for r in roots if r not in sys.stdlib_module_names and r not in ("app", "__future__")}


def declared_distributions() -> set[str]:
    data = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirements = list(data["dependencies"]) + [r for group in ("api", "db") for r in data["optional-dependencies"][group]]
    return {re.split(r"[<>=!~\[ ]", r.strip())[0].lower() for r in requirements}


DISTRIBUTION_OF = {"pandas": "pandas", "numpy": "numpy", "openpyxl": "openpyxl", "xlrd": "xlrd",
                   "fastapi": "fastapi", "starlette": "fastapi", "uvicorn": "uvicorn",
                   "psycopg": "psycopg", "jwt": "pyjwt", "pydantic": "fastapi"}      # starlette comes with fastapi


def test_every_third_party_import_is_declared_in_pyproject():
    declared = declared_distributions()
    for path in APP.rglob("*.py"):
        for root in third_party_imports(path):
            assert root in DISTRIBUTION_OF, f"{path.relative_to(BACKEND)} imports {root}: add it to pyproject and this map"
            assert DISTRIBUTION_OF[root] in declared, f"{root} is imported but {DISTRIBUTION_OF[root]} is not declared"


def test_domain_logic_does_not_import_web_database_or_queue_frameworks():
    forbidden = {"fastapi", "starlette", "sqlalchemy", "celery", "redis", "psycopg", "uvicorn"}
    for package in ("profiling", "permissions", "accounts", "ingest", "core"):
        for path in (APP / package).rglob("*.py"):
            found = third_party_imports(path) & forbidden
            assert not found, f"{path.relative_to(BACKEND)} imports {found} (ADR 0002)"


def test_the_layering_check_itself_detects_a_forbidden_import():
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        sample = Path(folder) / "sample.py"
        sample.write_text(
            "import os\nfrom fastapi import FastAPI\nimport sqlalchemy.orm\nfrom app.core import errors\n",
            encoding="utf-8",
        )
        assert third_party_imports(sample) == {"fastapi", "sqlalchemy"}


def test_dev_dependencies_cover_what_the_tests_import():
    data = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]["dev"]
    names = {re.split(r"[<>=!~\[ ]", r)[0].lower() for r in data}
    assert {"pytest", "pytest-cov", "scipy", "httpx", "pyyaml", "ruff"} <= names


# ---------------------------------------------------------------- repository files and documentation
def test_gitignore_protects_secrets_and_keeps_the_example():
    lines = read(".gitignore").splitlines()
    for line in (".env", "!.env.example", "__pycache__/", "node_modules/", ".pytest_cache/"):
        assert line in lines
    assert lines.index("!.env.example") > lines.index(".env.*")


def test_makefile_targets_point_at_existing_files():
    make = read("Makefile")
    assert "scripts/init_env.py" in make and (ROOT / "scripts/init_env.py").is_file()
    for target in ("setup", "up", "test", "lint"):
        assert re.search(rf"^{target}:", make, re.MULTILINE)


def test_pull_request_template():
    text = read(".github/PULL_REQUEST_TEMPLATE.md")
    assert "Acceptance criteria" in text and "- [ ] Tests added" in text and "Not tested" in text


def test_issue_forms_are_valid():
    for name in ("feature", "bug"):
        form = yaml.safe_load(read(f".github/ISSUE_TEMPLATE/{name}.yml"))
        assert form["name"] and form["description"] and form["body"]
        ids = [item["id"] for item in form["body"] if "id" in item]
        assert len(ids) == len(set(ids)) and ids
    feature = yaml.safe_load(read(".github/ISSUE_TEMPLATE/feature.yml"))
    required = {i["id"] for i in feature["body"] if i.get("validations", {}).get("required")}
    assert {"feature_id", "priority", "acceptance"} <= required
    assert yaml.safe_load(read(".github/ISSUE_TEMPLATE/config.yml"))["blank_issues_enabled"] is False


def test_architecture_decision_records():
    folder = ROOT / "docs/adr"
    records = sorted(p for p in folder.glob("*.md") if re.fullmatch(r"\d{4}-[a-z0-9-]+\.md", p.name))
    numbers = [p.name[:4] for p in records]
    assert numbers == [f"{i:04d}" for i in range(len(records))]
    index = (folder / "README.md").read_text(encoding="utf-8")
    for path in records:
        text = path.read_text(encoding="utf-8")
        for heading in ("## Context", "## Decision", "## Consequences"):
            assert heading in text, f"{path.name} lacks {heading}"
        assert re.search(r"^Status: \S", text, re.MULTILINE) and re.search(r"^Date: ", text, re.MULTILINE)
        if path.name != "0000-template.md":
            assert path.name in index, f"{path.name} is not in the index"


def test_relative_links_in_the_markdown_files_point_at_existing_files():
    files = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", BACKEND / "README.md", *(ROOT / "docs").rglob("*.md")]
    for path in files:
        for target in re.findall(r"\]\(((?!https?:|#|mailto:)[^)\s]+)\)", path.read_text(encoding="utf-8")):
            assert (path.parent / target.split("#")[0]).exists(), f"{path.relative_to(ROOT)} links to missing {target}"