"""The source launcher uses one locked dependency graph on both paths."""

import os
import sys

import pytest

import run


def _paths(root):
    venv = root / ".venv-uv"
    bindir = venv / ("Scripts" if os.name == "nt" else "bin")
    return (
        venv,
        bindir / ("python.exe" if os.name == "nt" else "python"),
        bindir / ("uv.exe" if os.name == "nt" else "uv"),
    )


def _setup(tmp_path, monkeypatch, existing_uv):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(run.shutil, "which", lambda _: existing_uv)
    monkeypatch.setattr(sys, "argv", ["run.py", "--help"])


def test_system_uv_runs_locked(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, "system-uv")
    calls = []
    monkeypatch.setattr(run, "_run", lambda cmd: calls.append(cmd) or 7)
    assert run.main() == 7
    assert calls == [
        ["system-uv", "run", "--locked", "--no-dev", "python", "main.py", "--help"]
    ]
    assert not (tmp_path / ".venv-uv").exists()


def test_first_run_bootstraps_uv_and_reuses_it(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, None)
    venv, py, uv = _paths(tmp_path)
    calls = []

    def execute(cmd):
        calls.append(cmd)
        if cmd[1:3] == ["-m", "venv"]:
            py.parent.mkdir(parents=True)
            py.touch()
        elif cmd[1:4] == ["-m", "pip", "install"]:
            uv.touch()
        return 0

    monkeypatch.setattr(run, "_run", execute)
    assert run.main() == 0
    assert calls == [
        [sys.executable, "-m", "venv", str(venv)],
        [
            str(py),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            run.BOOTSTRAP_UV,
        ],
        [str(uv), "run", "--locked", "--no-dev", "python", "main.py", "--help"],
    ]
    calls.clear()
    assert run.main() == 0
    assert calls == [
        [str(uv), "run", "--locked", "--no-dev", "python", "main.py", "--help"]
    ]


def test_failed_bootstrap_stops_without_unlocked_install(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, None)
    _, py, _ = _paths(tmp_path)
    py.parent.mkdir(parents=True)
    py.touch()
    calls = []
    monkeypatch.setattr(run, "_run", lambda cmd: calls.append(cmd) or 1)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == 1
    assert len(calls) == 1
    assert calls[0][1:4] == ["-m", "pip", "install"]
