"""scripts/init_env.py: first-time setup with random secrets (NFR-14)."""
import importlib.util
import os
import re
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("init_env", ROOT / "scripts" / "init_env.py")
init_env = importlib.util.module_from_spec(spec)
spec.loader.exec_module(init_env)

TEMPLATE = (ROOT / ".env.example").read_text(encoding="utf-8")


def values(text):
    return {line.partition("=")[0]: line.partition("=")[2] for line in text.splitlines()
            if "=" in line and not line.lstrip().startswith("#")}


def test_placeholders_are_replaced_by_random_secrets():
    result = values(init_env.render_env(TEMPLATE))
    assert not result["SESSION_SECRET"].startswith("change-me") and len(result["SESSION_SECRET"]) >= 48
    assert not result["POSTGRES_PASSWORD"].startswith("change-me") and len(result["POSTGRES_PASSWORD"]) >= 24


def test_secrets_are_url_safe_so_they_can_sit_inside_database_urls():
    for _ in range(50):
        result = values(init_env.render_env(TEMPLATE))
        assert re.fullmatch(r"[A-Za-z0-9_-]+", result["POSTGRES_PASSWORD"])
        assert re.fullmatch(r"[A-Za-z0-9_-]+", result["SESSION_SECRET"])


def test_every_run_gives_different_secrets():
    a, b = values(init_env.render_env(TEMPLATE)), values(init_env.render_env(TEMPLATE))
    assert a["SESSION_SECRET"] != b["SESSION_SECRET"] and a["POSTGRES_PASSWORD"] != b["POSTGRES_PASSWORD"]


def test_everything_else_is_copied_unchanged():
    rendered = init_env.render_env(TEMPLATE).splitlines()
    original = TEMPLATE.splitlines()
    assert len(rendered) == len(original)
    changed = [i for i, (a, b) in enumerate(zip(original, rendered)) if a != b]
    assert {original[i].partition("=")[0] for i in changed} == {"SESSION_SECRET", "POSTGRES_PASSWORD"}


def test_values_already_chosen_are_never_overwritten():
    text = "SESSION_SECRET=my-own-secret-that-is-long-enough-123456\nPOSTGRES_PASSWORD=hunter22\nOTHER=x\n"
    assert init_env.render_env(text) == text


def test_inline_comments_after_a_placeholder_are_handled():
    rendered = init_env.render_env("SESSION_SECRET=change-me-please   # keep it safe\n", {"SESSION_SECRET": lambda: "FIXED"})
    assert rendered == "SESSION_SECRET=FIXED\n"


def test_main_creates_the_file_once_and_keeps_it_private():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / ".env.example").write_text(TEMPLATE, encoding="utf-8")
        assert init_env.main([], root) == 0
        created = (root / ".env").read_text()
        assert not values(created)["SESSION_SECRET"].startswith("change-me")
        if os.name == "posix":
            assert (root / ".env").stat().st_mode & 0o777 == 0o600
        init_env.main([], root)
        assert (root / ".env").read_text() == created                         # not overwritten
        init_env.main(["--force"], root)
        assert (root / ".env").read_text() != created                         # replaced on request
