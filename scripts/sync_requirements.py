#!/usr/bin/env python3
"""Generate local pip-compatible exports from the checked uv.lock; do not commit them.

Usage (from project root):
    python scripts/sync_requirements.py            # overwrite files
    python scripts/sync_requirements.py --check     # exit 1 if local exports are missing or stale
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TARGETS: list[tuple[Path, list[str]]] = [
    (
        ROOT / "requirements.txt",
        [
            "uv",
            "export",
            "--format",
            "requirements-txt",
            "--no-hashes",
            "--no-emit-project",
            "--locked",
            # Runtime-only: exclude the dev group so this file stays minimal
            # for end users / supporters. Dev deps live in requirements-dev.txt.
            "--no-dev",
        ],
    ),
    (
        ROOT / "requirements-dev.txt",
        [
            "uv",
            "export",
            "--format",
            "requirements-txt",
            "--no-hashes",
            "--no-emit-project",
            "--locked",
            "--group",
            "dev",
        ],
    ),
]


def _generate(cmd: list[str]) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True, check=True, cwd=ROOT)  # noqa: S603
    return result.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync requirements from uv.lock")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 if local exports are missing or stale",
    )
    args = parser.parse_args()

    stale = False
    for path, cmd in TARGETS:
        expected = _generate(cmd)
        current = path.read_text(encoding="utf-8") if path.exists() else ""

        if current == expected:
            continue

        if args.check:
            print(f"[x] {path.name} is out-of-date")
            stale = True
        else:
            path.write_text(expected, encoding="utf-8")
            print(f"[ok] Updated {path.name}")

    if args.check and stale:
        print("\nRun: python scripts/sync_requirements.py")
        return 1

    if not stale and args.check:
        print("[ok] All requirements files are up-to-date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
