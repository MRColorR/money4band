#!/usr/bin/env python3
"""Check staged files for credentials or scan tracked files in CI.

Install:
    cp scripts/check-secrets.py .git/hooks/pre-commit
    chmod +x .git/hooks/pre-commit

Or use with the pre-commit framework (see .pre-commit-config.yaml).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

# Patterns that indicate real credentials (not placeholders).
# Each tuple: (compiled_regex, human_readable_description)
CREDENTIAL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"""(?:password|passwd|secret|token|apikey|api_key|cid)"""
            r"""[\s]*[=:]\s*["']?(?!your)[a-zA-Z0-9/+_.@-]{3,}""",
            re.IGNORECASE,
        ),
        "Possible hardcoded credential (non-placeholder value)",
    ),
    (
        re.compile(r"PACKETSTREAM_CID=(?!yourPACKETSTREAMCID)(?!$)\S+"),
        "Real PacketStream CID detected",
    ),
]

# CI uses recognizable credential formats to avoid treating Python variable
# references or documentation placeholders as literal credentials.
TRACKED_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{40,255})\b"
        ),
        "GitHub token format",
    ),
    (
        re.compile(
            r"-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----"
        ),
        "Private key header",
    ),
    (
        re.compile(
            r"https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d{15,22}/[\w-]{30,}"
        ),
        "Discord webhook credential",
    ),
    (
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{25,}\b"),
        "Slack token format",
    ),
]

# Files/patterns to skip (binary, generated, docs that discuss credentials)
SKIP_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\.env\.example$"),
    re.compile(r"\.env$"),
    re.compile(r"docker-compose\.yaml$"),
    re.compile(r"docs/"),
    re.compile(r"\.github/copilot-instructions\.md$"),
    re.compile(r"\.md$"),  # Documentation files may reference credential patterns
    re.compile(r"tests/"),
    re.compile(r"\.pyc$"),
    re.compile(r"\.png$|\.jpg$|\.gif$|\.ico$"),
    re.compile(r"scripts/check-secrets\.py$"),  # This file itself
    re.compile(r"\.pre-commit-config\.yaml$"),
]


def get_index_files(all_tracked: bool) -> list[str]:
    """Get paths from the index. Retain the staged-only hook default."""
    command = (
        ["git", "ls-files", "--cached", "-z"]
        if all_tracked
        else ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM", "-z"]
    )
    result = subprocess.run(  # noqa: S603
        command, capture_output=True, check=True
    )
    return list(
        dict.fromkeys(
            path for path in result.stdout.decode("utf-8").split("\0") if path
        )
    )


def should_skip(filepath: str) -> bool:
    """Check if a file should be skipped."""
    return any(pat.search(filepath) for pat in SKIP_PATTERNS)


def check_file(
    filepath: str, patterns: list[tuple[re.Pattern[str], str]]
) -> list[tuple[int, str]]:
    """Return matching line numbers and rule labels without retaining values."""
    try:
        # Read the version from the Git index. CI uses a clean checkout.
        result = subprocess.run(  # noqa: S603
            ["git", "show", f":{filepath}"],  # noqa: S607
            capture_output=True,
            check=True,
        )
        lines = result.stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return []  # Binary file
    findings = []
    for line_num, line in enumerate(lines, start=1):
        if patterns is CREDENTIAL_PATTERNS and line.strip().startswith(("#", "//")):
            continue
        for pattern, description in patterns:
            if pattern.search(line):
                findings.append((line_num, description))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--all-tracked",
        action="store_true",
        help="Scan tracked source files for recognizable credential formats",
    )
    args = parser.parse_args()
    patterns = TRACKED_PATTERNS if args.all_tracked else CREDENTIAL_PATTERNS
    scanned = 0
    failed = False
    for filepath in get_index_files(args.all_tracked):
        if should_skip(filepath):
            continue
        scanned += 1
        for line_num, description in check_file(filepath, patterns):
            print(f"{filepath}:{line_num}: {description}")
            failed = True

    if args.all_tracked:
        print(f"Checked {scanned} tracked files for supported credential formats.")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
