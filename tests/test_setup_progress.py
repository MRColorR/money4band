"""Tests for setup_progress module."""

import os

import pytest

from money4band.core.progress import (
    clear_progress,
    is_step_done,
    load_progress,
    save_progress,
)


@pytest.fixture(autouse=True)
def _isolate_progress_file(tmp_path, monkeypatch):
    """Point the progress file at a temp directory so tests don't touch real config."""
    progress_file = str(tmp_path / ".setup_progress.json")
    monkeypatch.setattr("money4band.core.progress.PROGRESS_FILE", progress_file)
    yield progress_file


def test_load_progress_returns_empty_when_no_file(_isolate_progress_file):
    assert load_progress() == {}


def test_save_and_load_roundtrip(_isolate_progress_file):
    save_progress([1, 3, 5])
    data = load_progress()
    assert data["completed_steps"] == [1, 3, 5]


def test_save_deduplicates_and_sorts(_isolate_progress_file):
    save_progress([3, 1, 3, 5, 1])
    data = load_progress()
    assert data["completed_steps"] == [1, 3, 5]


def test_clear_progress_removes_file(_isolate_progress_file):
    save_progress([1])
    assert os.path.isfile(_isolate_progress_file)
    clear_progress()
    assert not os.path.isfile(_isolate_progress_file)


def test_clear_progress_noop_when_no_file(_isolate_progress_file):
    # Should not raise
    clear_progress()


def test_is_step_done_true():
    progress = {"completed_steps": [1, 2, 3]}
    assert is_step_done(progress, 2) is True


def test_is_step_done_false():
    progress = {"completed_steps": [1, 3]}
    assert is_step_done(progress, 2) is False


def test_is_step_done_empty_progress():
    assert is_step_done({}, 1) is False


def test_load_progress_handles_corrupt_file(_isolate_progress_file):
    with open(_isolate_progress_file, "w") as f:
        f.write("not valid json {{{")
    assert load_progress() == {}


def test_draft_progress_roundtrips_without_plaintext(
    monkeypatch, tmp_path, _isolate_progress_file
):
    monkeypatch.setenv("M4B_DATA_DIR", str(tmp_path / ".m4b"))
    save_progress(
        [1, 2], draft={"apps": {"probe": {"token": "synthetic-resume-token"}}}
    )
    with open(_isolate_progress_file, encoding="utf-8") as file:
        assert "synthetic-resume-token" not in file.read()
    assert (
        load_progress()["draft"]["apps"]["probe"]["token"] == "synthetic-resume-token"
    )


def test_progress_is_scoped_to_the_selected_user_config(monkeypatch, tmp_path):
    monkeypatch.setenv("M4B_DATA_DIR", str(tmp_path / ".m4b"))
    default = tmp_path / "user-config.json"
    alternate = tmp_path / "alternate.json"
    custom = tmp_path / "custom" / "user-config.json"
    save_progress([1], draft={"mode": "default"}, user_config_path=default)
    assert load_progress() == {"completed_steps": [1], "draft": {"mode": "default"}}
    for path in (alternate, custom):
        assert load_progress(path) == {}
        save_progress([2], draft={"mode": path.name}, user_config_path=path)
        assert load_progress(path)["draft"]["mode"] == path.name
        clear_progress(path)
        assert load_progress(path) == {}
        assert load_progress(default)["draft"]["mode"] == "default"
