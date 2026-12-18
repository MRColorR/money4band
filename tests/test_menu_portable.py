"""Interactive entry points for release selection and portable state."""

from argparse import Namespace
from unittest.mock import Mock, call

import pytest


def test_system_info_update_installs_explicit_version_after_confirmation(
    monkeypatch, capsys, tmp_path
):
    from money4band.system import info

    answers = iter(
        ["u", "nonsense", "2", "main", "2", "v5.1.2", "n", "u", "2", "5.1.2", "y", "b"]
    )
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(
        info, "load_json_config", lambda *a: {"project": {"project_version": "5.2.0"}}
    )
    monkeypatch.setattr(info, "with_installed_version", lambda config, **kw: config)
    monkeypatch.setattr(info, "resolve_catalog_config", Mock(return_value={}))
    monkeypatch.setattr(info, "show_system_info", Mock())
    apply = Mock(return_value=True)
    check = Mock()
    monkeypatch.setattr("money4band.updater.apply_update", apply)
    monkeypatch.setattr("money4band.updater.check_for_update", check)
    monkeypatch.setattr("money4band.ui.prompt.pause", Mock())

    info.main("fixture.json", "fixture.json", str(tmp_path / "user.json"))
    assert apply.call_args_list == [call("5.1.2")]
    check.assert_not_called()
    output = capsys.readouterr().out
    assert "Choose" in output and "5.1.2" in output and "Update cancelled" in output


@pytest.mark.parametrize("command", ["backup", "restore"])
def test_portable_menu_confirms_without_discarding_custom_paths(
    monkeypatch, capsys, tmp_path, command
):
    user = tmp_path / "custom-user.json"
    cfg = tmp_path / "custom-project.json"
    args = Namespace(
        config_dir=str(tmp_path), config_m4b_file=cfg.name, config_usr_file=user.name
    )
    archive = tmp_path / "portable state.zip"
    operation = Mock(side_effect=[SystemExit(1), None])
    monkeypatch.setattr("main._portable_installation", operation)
    monkeypatch.setattr("money4band.ui.prompt.pause", Mock())
    answers = iter(["", str(archive), "", str(archive), "y", str(archive), "y"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    import main

    assert not main._interactive_portable(args, command)
    assert not main._interactive_portable(args, command)
    assert not main._interactive_portable(args, command)
    assert main._interactive_portable(args, command)
    for seen in operation.call_args_list:
        dispatch = seen.args[0]
        assert dispatch.command == command
        assert dispatch.portable == str(archive)
        assert main._resolve_paths(dispatch) == (str(cfg), str(cfg), str(user))
    output = capsys.readouterr().out.lower()
    assert "credentials" in output and "stop" in output


def test_first_launch_can_offer_restore_before_opening_dashboard(tmp_path, monkeypatch):
    import main

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    args = Namespace(
        command=None,
        config_dir=str(config_dir),
        config_m4b_file="m4b-config.json",
        config_usr_file="user-config.json",
    )
    monkeypatch.setattr(main, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        main, "_build_parser", lambda: Mock(**{"parse_args.return_value": args})
    )
    monkeypatch.setattr(main, "_setup_logging", Mock())
    monkeypatch.setattr(main, "_cmd_menu", Mock())
    restored_user = config_dir / "user-config.json"

    def restore_before_init(seen_args, command):
        assert seen_args is args
        assert command == "restore"
        assert not restored_user.exists()
        restored_user.write_text("{}", encoding="utf-8")
        return True

    monkeypatch.setattr(main, "_interactive_portable", restore_before_init)
    monkeypatch.setattr(
        main,
        "_handle_dashboard_auto_start",
        lambda *a: (
            None
            if restored_user.exists()
            else pytest.fail("Dashboard seeded config before restore")
        ),
    )
    monkeypatch.setattr("builtins.input", lambda _: "r")
    main._run_cli()
