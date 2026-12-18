"""Native advisory-lock proof across two isolated Money4Band processes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_HOLD_LOCK = """
import os
import sys

with open(sys.argv[1], "a+b") as lock:
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("locked", flush=True)
    sys.stdin.readline()
"""
_API_WRITE = """
import sys
from fastapi.testclient import TestClient
from money4band.api.server import app, configure

configure(sys.argv[1], sys.argv[1], user_file="custom.json")
with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 1234)) as client:
    response = client.put("/api/config/user", json={"data":{"settings":{"marker":"new"}}})
    print(response.status_code, response.text)
    assert client.get("/api/config/user").status_code == 200
"""


@pytest.mark.parametrize("surface", ["CLI", "API"])
def test_other_process_cannot_overwrite_the_selected_configuration(tmp_path, surface):
    actual = tmp_path / "custom.json"
    initial = b'{"settings":{"marker":"old"}}'
    actual.write_bytes(initial)
    default = tmp_path / "user-config.json"
    default.write_bytes(b'{"settings":{"marker":"untouched"}}')
    (tmp_path / "template.json").write_text(
        '{"settings":{"marker":"new"}}', encoding="utf-8"
    )
    env = {**os.environ, "M4B_DATA_DIR": str(tmp_path / "runtime")}
    env["DOCKER_HOST"] = (
        "npipe:////./pipe/m4b-test-disabled"
        if os.name == "nt"
        else "unix:///tmp/m4b-no-daemon.sock"
    )
    arguments = (
        [
            "main.py",
            "--config-dir",
            str(tmp_path),
            "--config-usr-file",
            "custom.json",
            "--template-user-config-path",
            str(tmp_path / "template.json"),
            "--log-dir",
            str(tmp_path / "logs"),
            "reset",
        ]
        if surface == "CLI"
        else ["-c", _API_WRITE, str(tmp_path)]
    )
    with subprocess.Popen(  # noqa: S603 - fixed fixture command
        [sys.executable, "-c", _HOLD_LOCK, str(tmp_path / ".custom.json.m4b-lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=_ROOT,
        env=env,
        text=True,
    ) as holder:
        try:
            assert holder.stdout.readline().strip() == "locked"
            held = subprocess.run(  # noqa: S603 - fixed fixture command
                [sys.executable, *arguments],
                check=False,
                input="y\n",
                capture_output=True,
                timeout=15,
                text=True,
                cwd=_ROOT,
                env=env,
            )
            if surface == "CLI":
                assert held.returncode != 0
            else:
                assert held.stdout.startswith("409 "), held
            assert "wait" in (held.stdout + held.stderr).lower()
            if surface == "CLI":
                read_only = subprocess.run(  # noqa: S603 - fixed fixture command
                    [sys.executable, *arguments[:-1], "config", "view"],
                    check=True,
                    capture_output=True,
                    timeout=15,
                    text=True,
                    cwd=_ROOT,
                    env=env,
                )
                assert "marker" in read_only.stdout
            assert actual.read_bytes() == initial
            assert json.loads(default.read_bytes())["settings"]["marker"] == "untouched"
        finally:
            holder.communicate("\n", timeout=5)

    after = subprocess.run(  # noqa: S603 - fixed fixture command
        [sys.executable, *arguments],
        check=False,
        input="y\n",
        capture_output=True,
        timeout=15,
        text=True,
        cwd=_ROOT,
        env=env,
    )
    assert after.returncode == 0, after
    if surface == "API":
        assert after.stdout.startswith("200 "), after
        assert json.loads(actual.read_bytes())["settings"]["marker"] == "new"
