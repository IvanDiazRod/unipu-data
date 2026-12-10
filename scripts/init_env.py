#!/usr/bin/env python3
"""Create `.env` from `.env.example` with fresh random secrets: the one command for a first local setup (NFR-14).

    python scripts/init_env.py            # creates .env; does nothing if it already exists
    python scripts/init_env.py --force    # replaces it (asks no questions: use with care)

Only the values that are still placeholders are replaced; everything else is copied as it is.
"""
from __future__ import annotations

import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERATED = {
    "SESSION_SECRET": lambda: secrets.token_urlsafe(48),
    "POSTGRES_PASSWORD": lambda: secrets.token_urlsafe(24),
}
PLACEHOLDER = re.compile(r"^change-me", re.IGNORECASE)


def render_env(template: str, make=None) -> str:
    """The template with every placeholder secret replaced by a random one."""
    make = make or GENERATED
    lines = []
    for line in template.splitlines():
        name, sep, rest = line.partition("=")
        if sep and name in make:
            value = rest.split("#", 1)[0].strip()
            if PLACEHOLDER.match(value):
                line = f"{name}={make[name]()}"
        lines.append(line)
    return "\n".join(lines) + "\n"


def main(argv: list[str], root: Path = ROOT) -> int:
    target, template = root / ".env", root / ".env.example"
    if target.exists() and "--force" not in argv:
        print(f"{target.name} already exists: nothing changed (use --force to replace it).")
        return 0
    target.write_text(render_env(template.read_text(encoding="utf-8")), encoding="utf-8")
    target.chmod(0o600)                                  # readable only by you
    print(f"Created {target.name} with new random secrets. Next: docker compose up --build")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
