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


@pytest.mark.parametrize("watchtower", [False, True])
def test_wizard_offers_lifecycle_notifications_with_either_watchtower_setting(
    watchtower, monkeypatch
):
    from money4band.apps import setup

    user = {"apps": {}, "watchtower": {"enabled": watchtower}}
    monkeypatch.setattr(setup.loader, "load_json_config", lambda *a: user)
    monkeypatch.setattr(
        setup.loader, "load_app_config_with_overlays", lambda *a, **k: {}
    )
    monkeypatch.setattr(setup.loader, "with_installed_version", lambda *a: user)
    monkeypatch.setattr(setup, "_choose_connection", lambda *a: ([], "mixed", "all"))
    monkeypatch.setattr(setup, "_review_apps", lambda *a: "save")
    for name in (
        "save_progress",
        "clear_progress",
        "collect_user_info",
        "configure_apps",
        "setup_watchtower",
        "write_json",
        "generate_setup_summary",
        "pause",
    ):
        monkeypatch.setattr(setup, name, lambda *a, **k: None)
    monkeypatch.setattr("money4band.ui.banner.ensure_nickname", lambda *a: "fixture")
    monkeypatch.setattr("money4band.ui.banner.print_banner", lambda *a, **k: None)
    monkeypatch.setattr("money4band.ui.cls.cls", lambda: None)
    monkeypatch.setattr(
        "money4band.docker.stack_files.prepare_stack_files", lambda *a, **k: None
    )

    def configure_notifications(config):
        config["notifications"] = {"enabled": True, "url": "fixture"}

    monkeypatch.setattr(setup, "setup_notifications", configure_notifications)
    setup.main("app.json", "m4b.json", "user.json")
    assert user["notifications"]["enabled"] is True
