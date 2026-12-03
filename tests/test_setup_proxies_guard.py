"""Regression cases for a missing or unreadable local proxy list."""

from pathlib import Path

import pytest

from money4band.apps.setup import _choose_connection


@pytest.mark.parametrize("unreadable", [False, True])
def test_proxy_list_error_returns_to_connection_setup(
    tmp_path, monkeypatch, capsys, unreadable
):
    monkeypatch.chdir(tmp_path)
    if unreadable:
        (tmp_path / "proxies.txt").touch()

        def deny(*args, **kwargs):
            raise PermissionError

        monkeypatch.setattr(Path, "read_text", deny)
    answers = iter(["p", "", "/back", "d"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert _choose_connection({}, {}) == ([], "mixed", "all")
    output = capsys.readouterr().out
    assert ("Could not read" if unreadable else "Add at least one proxy") in output
