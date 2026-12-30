#!/usr/bin/env python3
"""Cross-platform launcher for Money4Band (Windows, macOS, Linux).

Sets up dependencies and starts the app, so a fresh checkout runs with a
single command. Uses the locked uv environment; bootstraps uv in a private
virtual environment if it is not installed. Requires Python 3.10+ and Docker.

Usage:
    python run.py [args...]      # any args are forwarded to the m4b CLI

Examples:
    python run.py                # interactive menu / first-run setup
    python run.py --help
    python run.py status
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MIN_PY = (3, 10)
BOOTSTRAP_UV = "uv==0.13.5"


def _die(msg: str, code: int = 1) -> None:
    print(f"[run] ERROR: {msg}", file=sys.stderr)
    print("[run] Ensure Python 3.10+ and Docker are installed.", file=sys.stderr)
    sys.exit(code)


def _run(cmd: list[str]) -> int:
    print(f"[run] $ {' '.join(cmd)}")
    return subprocess.run(cmd, check=False).returncode  # noqa: S603


def main() -> int:
    if sys.version_info < MIN_PY:
        _die(
            f"Python {MIN_PY[0]}.{MIN_PY[1]}+ required, found {sys.version.split()[0]}"
        )
    os.chdir(ROOT)
    args = sys.argv[1:]

    uv = shutil.which("uv")
    if uv is None:
        uv = _bootstrap_uv()
    return _run([uv, "run", "--locked", "--no-dev", "python", "main.py", *args])


def _bootstrap_uv() -> str:
    # Keep the tool outside the project environment: uv sync owns .venv and
    # must not remove its own executable while synchronising dependencies.
    venv = ROOT / ".venv-uv"
    bindir = venv / ("Scripts" if os.name == "nt" else "bin")
    py = bindir / ("python.exe" if os.name == "nt" else "python")
    uv = bindir / ("uv.exe" if os.name == "nt" else "uv")
    if not uv.is_file():
        print("[run] installing uv in a private virtual environment")
        if not py.is_file() and _run([sys.executable, "-m", "venv", str(venv)]) != 0:
            _die("failed to create uv tool environment")
        if (
            _run(
                [
                    str(py),
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    BOOTSTRAP_UV,
                ]
            )
            != 0
            or not uv.is_file()
        ):
            _die(
                "failed to install uv; install it manually from https://docs.astral.sh/uv/"
            )
    return str(uv)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
