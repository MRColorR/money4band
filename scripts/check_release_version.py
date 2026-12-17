#!/usr/bin/env python3
"""Verify release metadata against the tag used by GitHub Actions."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import tomllib


def validate_release_version(root: Path, tag: str) -> str:
    with (root / "pyproject.toml").open("rb") as metadata:
        project_version = tomllib.load(metadata)["project"]["version"]
    config = json.loads((root / "config/m4b-config.json").read_text(encoding="utf-8"))
    config_version = config["project"]["project_version"]
    if not isinstance(project_version, str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", project_version
    ):
        raise ValueError("The package version must have the form major.minor.patch.")
    if config_version != project_version:
        raise ValueError("The project configuration and package versions differ.")
    if tag and tag.removeprefix("v") != project_version:
        raise ValueError("The release tag does not match the project version.")
    return project_version


def main() -> int:
    try:
        version = validate_release_version(
            Path(__file__).resolve().parents[1], os.environ.get("RELEASE_TAG", "")
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"Release version check failed: {exc}", file=sys.stderr)
        return 1
    print(f"Release version verified: {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
