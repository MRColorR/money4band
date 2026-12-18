"""Tracked dashboard mode, launch flags and menu transitions."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from money4band.dashboard import menu, setup


def test_menu_uses_tracked_background_choices():
    assert [action for _, action in menu._MENU_ITEMS[:2]] == ["local", "web"]


def test_exposure_requires_confirmation_before_stopping_dashboard(
    monkeypatch, tmp_path
):
    stop = Mock()
    spawn = Mock()
    monkeypatch.setattr(menu, "_action_stop", stop)
    monkeypatch.setattr(setup, "read_dashboard_pid", Mock(return_value=42))
    monkeypatch.setattr(
        setup, "read_dashboard_binding", Mock(return_value=("127.0.0.1", 8088))
    )
    monkeypatch.setattr(setup, "spawn_dashboard_background", spawn)
    monkeypatch.setattr(
        "money4band.ui.prompt.ask_question_yn", Mock(return_value=False)
    )
    config = str(tmp_path)
    menu._action_start_background_web(config, 8088)
    stop.assert_not_called()
    spawn.assert_not_called()


def test_frozen_windows_background_has_no_console(monkeypatch, tmp_path):
    import subprocess
    import sys

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", 0x08, raising=False)
    proc = SimpleNamespace(pid=4321)
    with (
        patch("subprocess.Popen", return_value=proc) as popen,
        patch.object(setup, "write_dashboard_pid"),
    ):
        setup.spawn_dashboard_background(str(tmp_path), str(tmp_path), port=9001)
    kwargs = popen.call_args.kwargs
    assert kwargs["creationflags"] & 0x08000000
    assert not kwargs["creationflags"] & 0x08
    assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    assert setup.read_dashboard_owner(str(tmp_path)) == "manual"


def test_binding_reports_legacy_listener_not_configured_port(
    monkeypatch, tmp_path, capsys
):
    config = str(tmp_path)
    (tmp_path / "user-config.json").write_text(
        '{"m4b_dashboard":{"port":8088}}', encoding="utf-8"
    )
    setup.write_dashboard_owner(config, "auto")
    monkeypatch.setattr(setup, "read_dashboard_pid", lambda _: 42)
    monkeypatch.setattr(setup, "_dashboard_listeners", lambda pid: [("0.0.0.0", 8090)])
    setup.print_dashboard_status(config)
    result = capsys.readouterr().out
    assert "web-exposed" in result and "8090" in result and "8088" not in result


def test_failed_switch_restores_previous_host_and_port(monkeypatch, tmp_path):
    config = str(tmp_path)
    monkeypatch.setattr(setup, "read_dashboard_pid", Mock(return_value=42))
    monkeypatch.setattr(
        setup, "read_dashboard_binding", Mock(return_value=("0.0.0.0", 8089))
    )
    stop = Mock(return_value=True)
    monkeypatch.setattr(menu, "_action_stop", stop)
    launch = Mock(side_effect=[False, True])
    monkeypatch.setattr(menu, "_launch_dashboard", launch)
    menu._action_start_background(config, 8088)
    stop.assert_called_once_with(config)
    assert [
        (item.kwargs["host"], item.kwargs["port"]) for item in launch.call_args_list
    ] == [
        ("127.0.0.1", 8089),
        ("0.0.0.0", 8089),
    ]


def test_stop_refuses_reused_pid_without_signaling_it(monkeypatch, tmp_path):
    cfg = str(tmp_path)
    setup.write_dashboard_pid(cfg, 101)
    monkeypatch.setattr(setup, "_is_pid_alive", lambda pid: True)
    unrelated = Mock()
    unrelated.cmdline.return_value = ["other-program", "task"]
    monkeypatch.setattr(setup.psutil, "Process", Mock(return_value=unrelated))
    kill = Mock()
    monkeypatch.setattr("os.kill", kill)

    with pytest.raises(OSError, match="another process"):
        setup.stop_tracked_dashboard(cfg, 101)
    kill.assert_not_called()


@pytest.mark.parametrize(
    "final_status", [setup.psutil.STATUS_ZOMBIE, setup.psutil.STATUS_RUNNING]
)
def test_stop_only_reports_a_dashboard_that_remains_active(
    monkeypatch, tmp_path, final_status
):
    cfg = str(tmp_path)
    setup.write_dashboard_pid(cfg, 101)
    monkeypatch.setattr(setup, "_is_pid_alive", lambda pid: True)
    dashboard = Mock()
    dashboard.cmdline.return_value = ["Money4Band", "dashboard", "serve"]
    dashboard.children.return_value = []
    dashboard.status.return_value = final_status
    monkeypatch.setattr(setup.psutil, "Process", Mock(return_value=dashboard))
    monkeypatch.setattr("os.kill", Mock())
    monkeypatch.setattr(
        setup.psutil, "wait_procs", Mock(return_value=([], [dashboard]))
    )

    if final_status == setup.psutil.STATUS_RUNNING:
        with pytest.raises(OSError, match="did not finish stopping"):
            setup.stop_tracked_dashboard(cfg, 101)
        assert setup.read_dashboard_pid(cfg) == 101
    else:
        setup.stop_tracked_dashboard(cfg, 101)
        assert setup.read_dashboard_pid(cfg) is None


def test_manual_dashboard_survives_launcher_exit(monkeypatch, tmp_path):
    import main

    config = str(tmp_path)
    stop = Mock()
    monkeypatch.setattr(setup, "read_dashboard_pid", Mock(return_value=101))
    monkeypatch.setattr(setup, "stop_tracked_dashboard", stop)
    monkeypatch.setattr(
        main, "_encrypt_on_exit_paths", [str(tmp_path / "profile.json")]
    )

    setup.write_dashboard_owner(config, "manual")
    main._stop_dashboard_best_effort()
    stop.assert_not_called()

    setup.write_dashboard_owner(config, "auto")
    main._stop_dashboard_best_effort()
    stop.assert_called_once_with(config, 101)
