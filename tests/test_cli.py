"""Tests for CLI subcommand parsing, dispatch, and handler correctness.

These tests verify:
- Parser construction and subcommand routing
- That each handler passes the *correct config paths* (not just "was called")
- Auto-backup is triggered on destructive commands and NOT on non-destructive ones
- Edge cases: unknown subcommands, malformed flags, empty argv
- get_active_profiles logic with various partial/mangled configs
"""

import argparse
import os
import sys
import types
from unittest.mock import Mock

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_main(monkeypatch, tmp_path):
    """Ensure main module can be imported without side-effects."""
    monkeypatch.setattr("os.chdir", lambda _: None)
    monkeypatch.setattr("main.BASE_DIR", str(tmp_path))


def _make_args(tmp_path, command=None, extra_argv=None):
    """Build parsed args from argv, pointing --config-dir at tmp_path."""
    from main import _build_parser

    argv = ["--config-dir", str(tmp_path)]
    if extra_argv:
        argv.extend(extra_argv)
    if command:
        argv.append(command)
    return _build_parser().parse_args(argv)


@pytest.mark.parametrize("foreign", [False, True])
def test_status_checks_ownership_without_generated_environment(
    tmp_path, monkeypatch, capsys, foreign
):
    from main import _cmd_status

    project = tmp_path / "m4b-config.json"
    project.write_text('{"project":{"compose_project_name":"owned"}}', encoding="utf-8")
    (tmp_path / "docker-compose.yaml").write_text("services: {}", encoding="utf-8")
    monkeypatch.setattr("main._ensure_user_config", Mock())
    verify = Mock(return_value=foreign)
    monkeypatch.setattr("money4band.docker.helper.compose_project_conflicts", verify)
    docker = Mock(return_value=types.SimpleNamespace(returncode=0, stdout=""))
    monkeypatch.setattr("main.subprocess.run", docker)
    health = Mock(return_value=[])
    monkeypatch.setattr("money4band.docker.monitor.get_stack_health", health)
    monkeypatch.setattr("main.loader.load_app_config_with_overlays", Mock())
    monkeypatch.setattr("money4band.apps.earnings.display_earnings_summary", Mock())

    _cmd_status(_make_args(tmp_path, "status"))

    verify.assert_called_once_with("owned", str(tmp_path))
    if foreign:
        docker.assert_not_called()
        health.assert_not_called()
        assert "belongs to another installation" in capsys.readouterr().out
    else:
        assert docker.call_args.args[0][:4] == ["docker", "compose", "-p", "owned"]
        health.assert_called_once_with(project_filter="owned")


@pytest.mark.parametrize("frozen", [False, True])
def test_update_reports_installed_version_with_custom_config(
    tmp_path, monkeypatch, capsys, frozen
):
    from main import _build_parser, _cmd_update

    release_dir = tmp_path
    if frozen:
        release_dir = tmp_path / "bundle"
        monkeypatch.setattr(sys, "_MEIPASS", str(release_dir), raising=False)
    installed = release_dir / "config"
    installed.mkdir(parents=True)
    (installed / "m4b-config.json").write_text(
        '{"project":{"project_version":"5.2.0"}}', encoding="utf-8"
    )
    custom = tmp_path / "custom"
    custom.mkdir()
    project = custom / "project.json"
    original = (
        b'{"project":{"project_version":"5.1.2","compose_project_name":"custom"}}'
    )
    project.write_bytes(original)
    checked = []

    def check_for_update(config, *, raise_on_error=False):
        assert raise_on_error
        checked.append(config["project"])
        return "5.2.1"

    monkeypatch.setattr("money4band.updater.check_for_update", check_for_update)
    monkeypatch.setattr("money4band.updater.apply_update", lambda _: True)
    args = _build_parser().parse_args(
        [
            "--config-dir",
            str(custom),
            "--config-m4b-file",
            project.name,
            "update",
            "--force",
        ]
    )
    _cmd_update(args)

    assert "v5.2.0 -> v5.2.1" in capsys.readouterr().out
    assert checked == [{"project_version": "5.2.0", "compose_project_name": "custom"}]
    assert project.read_bytes() == original


def _capture_module_call(monkeypatch, module_path):
    """Replace a module with a fake that records call arguments.

    Returns the ``captured`` dict - after the handler runs,
    ``captured["args"]`` holds the positional args tuple.
    """
    captured: dict = {}
    fake = types.ModuleType(module_path)
    # Return True: handlers (e.g. generate) treat a falsy result as
    # failure and sys.exit(1).
    fake.main = lambda *a, **kw: (captured.update(args=a, kwargs=kw), True)[1]
    monkeypatch.setitem(sys.modules, module_path, fake)
    return captured


# ---------------------------------------------------------------------------
# Parser construction
# ---------------------------------------------------------------------------


class TestBuildParser:
    def test_all_subcommands_present(self):
        from main import _build_parser

        parser = _build_parser()
        sub_action = next(
            a
            for a in parser._subparsers._group_actions
            if isinstance(a, argparse._SubParsersAction)
        )
        expected = {
            "setup",
            "import-setup",
            "stack",
            "status",
            "generate",
            "links",
            "reset",
            "clean",
            "proxy",
            "backup",
            "restore",
            "update",
            "config",
            "limit",
            "ip",
            "info",
            "dns",
            "notify",
            "apps",
            "validate",
            "app",
            "dashboard",
            "profile",
            "catalog",
        }
        assert set(sub_action.choices.keys()) == expected

    def test_no_subcommand_gives_none(self):
        from main import _build_parser

        assert _build_parser().parse_args([]).command is None

    def test_global_flags_propagate_through_subcommand(self):
        from main import _build_parser

        args = _build_parser().parse_args(
            ["--log-level", "DEBUG", "--config-dir", "/tmp/x", "stack", "stop"]
        )
        assert args.log_level == "DEBUG"
        assert args.config_dir == "/tmp/x"
        assert args.command == "stack"

    def test_unknown_subcommand_raises(self):
        from main import _build_parser

        with pytest.raises(SystemExit):
            _build_parser().parse_args(["nonexistent"])


# ---------------------------------------------------------------------------
# Dispatch table integrity
# ---------------------------------------------------------------------------


class TestDispatchTable:
    def test_dispatch_keys_match_parser_subcommands(self):
        """Every subcommand in the parser has a matching dispatch entry and vice-versa."""
        from main import _SUBCOMMAND_DISPATCH, _build_parser

        parser = _build_parser()
        sub_action = next(
            a
            for a in parser._subparsers._group_actions
            if isinstance(a, argparse._SubParsersAction)
        )
        assert set(_SUBCOMMAND_DISPATCH.keys()) == set(sub_action.choices.keys())


# ---------------------------------------------------------------------------
# _resolve_paths - verify custom config dir + filenames propagate
# ---------------------------------------------------------------------------


class TestResolvePaths:
    def test_default_filenames(self, tmp_path):
        from main import _resolve_paths

        args = _make_args(tmp_path)
        m4b, apps, user = _resolve_paths(args)
        assert os.path.basename(m4b) == "m4b-config.json"
        # The apps slot aliases to the folded catalog envelope in m4b-config.json.
        assert os.path.basename(apps) == "m4b-config.json"
        assert os.path.basename(user) == "user-config.json"
        # All must share the same directory
        assert os.path.dirname(m4b) == os.path.dirname(apps) == os.path.dirname(user)

    def test_custom_config_dir_reflected(self, tmp_path):
        from main import _resolve_paths

        custom = tmp_path / "my_cfg"
        args = _make_args(tmp_path, extra_argv=["--config-dir", str(custom)])
        m4b, _, _ = _resolve_paths(args)
        assert os.path.dirname(m4b) == str(custom)


# ---------------------------------------------------------------------------
# Handler argument correctness - the core regression tests
# Each handler must pass the right config paths in the right order.
# ---------------------------------------------------------------------------


class TestHandlerArguments:
    """Verify handlers forward the correct (apps, m4b, user) paths to downstream modules."""

    @pytest.fixture(autouse=True)
    def _noop_user_config(self, monkeypatch):
        monkeypatch.setattr("main._ensure_user_config", lambda *a, **kw: None)
        monkeypatch.setattr("main._auto_backup", lambda *a, **kw: None)
        monkeypatch.setattr("main._has_template_defaults", lambda *a, **kw: False)
        monkeypatch.setattr(
            "money4band.docker.helper.check_docker_ready", lambda *a, **kw: None
        )

    def test_setup_passes_apps_m4b_user_paths(self, monkeypatch, tmp_path):
        captured = _capture_module_call(monkeypatch, "money4band.apps.setup")
        from main import _cmd_setup

        _cmd_setup(_make_args(tmp_path, "setup"))

        a, m, u = captured["args"]
        assert a.endswith("m4b-config.json")  # apps slot aliases m4b-config
        assert m.endswith("m4b-config.json")
        assert u.endswith("user-config.json")
        # The dir portion must match --config-dir
        assert str(tmp_path) in a

    def test_stack_start_passes_apps_m4b_user_paths(self, monkeypatch, tmp_path):
        captured = _capture_module_call(monkeypatch, "money4band.docker.start")
        from main import _cmd_stack

        _cmd_stack(_make_args(tmp_path, extra_argv=["stack", "start"]))

        a, m, u = captured["args"]
        assert a.endswith("m4b-config.json")  # apps slot aliases m4b-config
        assert m.endswith("m4b-config.json")
        assert u.endswith("user-config.json")

    def test_stack_stop_passes_apps_m4b_user_paths(self, monkeypatch, tmp_path):
        captured = _capture_module_call(monkeypatch, "money4band.docker.stop")
        from main import _cmd_stack

        _cmd_stack(_make_args(tmp_path, extra_argv=["stack", "stop"]))

        a, m, u = captured["args"]
        assert a.endswith("m4b-config.json")  # apps slot aliases m4b-config
        assert m.endswith("m4b-config.json")
        assert u.endswith("user-config.json")

    def test_stack_restart_calls_stop_then_start(self, monkeypatch, tmp_path):
        call_order = []
        stop_mod = types.ModuleType("money4band.docker.stop")
        stop_mod.main = lambda *a, **kw: (call_order.append("stop"), True)[1]
        monkeypatch.setitem(sys.modules, "money4band.docker.stop", stop_mod)

        start_mod = types.ModuleType("money4band.docker.start")
        start_mod.main = lambda *a, **kw: (call_order.append("start"), True)[1]
        start_mod.check_saved_proxy_stacks = lambda *a: call_order.append("check")
        monkeypatch.setitem(sys.modules, "money4band.docker.start", start_mod)

        from main import _cmd_stack

        _cmd_stack(_make_args(tmp_path, extra_argv=["stack", "restart"]))

        assert call_order == ["check", "stop", "start"]

    def test_generate_passes_apps_m4b_user_paths(self, monkeypatch, tmp_path):
        captured = _capture_module_call(monkeypatch, "money4band.docker.generator")
        from main import _cmd_generate

        _cmd_generate(_make_args(tmp_path, "generate"))

        a, m, u = captured["args"]
        assert a.endswith("m4b-config.json")  # apps slot aliases m4b-config
        assert m.endswith("m4b-config.json")
        assert u.endswith("user-config.json")

    def test_links_passes_apps_m4b_user_paths(self, monkeypatch, tmp_path):
        captured = _capture_module_call(monkeypatch, "money4band.apps.catalog")
        from main import _cmd_links

        _cmd_links(_make_args(tmp_path, "links"))

        a, m, u = captured["args"]
        assert a.endswith("m4b-config.json")  # apps slot aliases m4b-config
        assert m.endswith("m4b-config.json")
        assert u.endswith("user-config.json")

    def test_proxy_passes_apps_m4b_user_paths(self, monkeypatch, tmp_path):
        captured = _capture_module_call(monkeypatch, "money4band.network.proxy_tools")
        from main import _cmd_proxy

        _cmd_proxy(_make_args(tmp_path, "proxy"))

        a, m, u = captured["args"]
        assert a.endswith("m4b-config.json")  # apps slot aliases m4b-config
        assert m.endswith("m4b-config.json")
        assert u.endswith("user-config.json")

    def test_status_no_compose_file_warns(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr("main.BASE_DIR", str(tmp_path))
        from main import _cmd_status

        _cmd_status(_make_args(tmp_path, "status"))
        assert "No compose files found" in capsys.readouterr().out

    def test_update_passes_m4b_config_to_checker(self, monkeypatch, tmp_path):
        received = {}
        monkeypatch.setattr(
            "main.loader.load_json_config",
            lambda p: {"_loaded_from": p, "project": {"project_version": "5.0.0"}},
        )
        monkeypatch.setattr(
            "money4band.updater.check_for_update",
            lambda cfg, **kwargs: (received.update(cfg=cfg), None)[1],
        )
        from main import _cmd_update

        _cmd_update(_make_args(tmp_path, "update"))
        assert received["cfg"]["_loaded_from"].endswith("m4b-config.json")


# ---------------------------------------------------------------------------
# apps detail: unknown app must exit non-zero so scripts can detect failure.
# ---------------------------------------------------------------------------


class TestAppsExitCode:
    _CATALOG = {
        "supported": {
            "active": True,
            "entries": [{"name": "earnapp", "dashboard_link": "https://x"}],
        }
    }

    @pytest.fixture(autouse=True)
    def _fake_catalog(self, monkeypatch):
        monkeypatch.setattr(
            "main.loader.load_app_config_with_overlays",
            lambda *a, **kw: self._CATALOG,
        )

    def test_unknown_app_exits_1(self, tmp_path, capsys):
        from main import _cmd_apps

        with pytest.raises(SystemExit) as exc:
            _cmd_apps(_make_args(tmp_path, extra_argv=["apps", "nosuchapp"]))
        assert exc.value.code == 1
        assert "not found" in capsys.readouterr().out

    def test_known_app_does_not_exit(self, tmp_path, capsys):
        from main import _cmd_apps

        _cmd_apps(_make_args(tmp_path, extra_argv=["apps", "earnapp"]))
        assert "earnapp" in capsys.readouterr().out.lower()


# ---------------------------------------------------------------------------
# generate: a failed regeneration must exit non-zero for scripted runs.
# ---------------------------------------------------------------------------


class TestGenerateExitCode:
    @pytest.fixture(autouse=True)
    def _noop_user_config(self, monkeypatch):
        monkeypatch.setattr("main._ensure_user_config", lambda *a, **kw: None)
        monkeypatch.setattr("main._auto_backup", lambda *a, **kw: None)

    def _fake_generator(self, monkeypatch, result):
        fake = types.ModuleType("money4band.docker.generator")
        fake.main = lambda *a, **kw: result
        monkeypatch.setitem(sys.modules, "money4band.docker.generator", fake)

    def test_generator_failure_exits_1(self, monkeypatch, tmp_path):
        self._fake_generator(monkeypatch, False)
        from main import _cmd_generate

        with pytest.raises(SystemExit) as exc:
            _cmd_generate(_make_args(tmp_path, "generate"))
        assert exc.value.code == 1

    def test_generator_success_does_not_exit(self, monkeypatch, tmp_path):
        self._fake_generator(monkeypatch, True)
        from main import _cmd_generate

        _cmd_generate(_make_args(tmp_path, "generate"))


# ---------------------------------------------------------------------------
# Auto-backup: destructive commands (setup, generate, reset) must trigger it;
# non-destructive commands (start, stop, links) must NOT.
# ---------------------------------------------------------------------------


class TestAutoBackup:
    def _run_handler(self, monkeypatch, tmp_path, handler_name, module_path=None):
        """Run a handler and return whether _auto_backup was invoked."""
        backup_called = {"yes": False}

        monkeypatch.setattr("main._ensure_user_config", lambda *a, **kw: None)
        monkeypatch.setattr(
            "main._auto_backup",
            lambda path: backup_called.update(yes=True, path=path),
        )
        monkeypatch.setattr(
            "money4band.docker.helper.check_docker_ready",
            lambda: None,
        )
        if module_path:
            _capture_module_call(monkeypatch, module_path)

        import main

        handler = getattr(main, handler_name)
        handler(_make_args(tmp_path, handler_name.replace("_cmd_", "")))
        return backup_called

    def test_setup_triggers_auto_backup(self, monkeypatch, tmp_path):
        result = self._run_handler(
            monkeypatch, tmp_path, "_cmd_setup", "money4band.apps.setup"
        )
        assert result["yes"], "_auto_backup must be called before setup"
        assert result["path"].endswith("user-config.json")

    def test_generate_triggers_auto_backup(self, monkeypatch, tmp_path):
        result = self._run_handler(
            monkeypatch, tmp_path, "_cmd_generate", "money4band.docker.generator"
        )
        assert result["yes"], "_auto_backup must be called before generate"

    def test_reset_triggers_auto_backup(self, monkeypatch, tmp_path):
        monkeypatch.setattr("main.reset_main", lambda **kw: None)
        result = self._run_handler(monkeypatch, tmp_path, "_cmd_reset")
        assert result["yes"], "_auto_backup must be called before reset"

    def test_stack_start_does_not_trigger_auto_backup(self, monkeypatch, tmp_path):
        backup_called = {"yes": False}
        monkeypatch.setattr("main._ensure_user_config", lambda *a, **kw: None)
        monkeypatch.setattr(
            "main._auto_backup",
            lambda path: backup_called.update(yes=True, path=path),
        )
        monkeypatch.setattr("money4band.docker.helper.check_docker_ready", lambda: None)
        monkeypatch.setattr("main._has_template_defaults", lambda *a, **kw: False)
        _capture_module_call(monkeypatch, "money4band.docker.start")
        from main import _cmd_stack

        _cmd_stack(_make_args(tmp_path, extra_argv=["stack", "start"]))
        assert not backup_called["yes"], "stack start must NOT auto-backup"

    def test_stack_stop_does_not_trigger_auto_backup(self, monkeypatch, tmp_path):
        backup_called = {"yes": False}
        monkeypatch.setattr("main._ensure_user_config", lambda *a, **kw: None)
        monkeypatch.setattr(
            "main._auto_backup",
            lambda path: backup_called.update(yes=True, path=path),
        )
        monkeypatch.setattr("money4band.docker.helper.check_docker_ready", lambda: None)
        _capture_module_call(monkeypatch, "money4band.docker.stop")
        from main import _cmd_stack

        _cmd_stack(_make_args(tmp_path, extra_argv=["stack", "stop"]))
        assert not backup_called["yes"], "stack stop must NOT auto-backup"

    def test_links_does_not_trigger_auto_backup(self, monkeypatch, tmp_path):
        result = self._run_handler(
            monkeypatch, tmp_path, "_cmd_links", "money4band.apps.catalog"
        )
        assert not result["yes"], "links must NOT auto-backup"


# ---------------------------------------------------------------------------
# Main entry point dispatch
# ---------------------------------------------------------------------------


class TestMainDispatch:
    def test_no_args_dispatches_to_menu(self, monkeypatch):
        called = {}
        monkeypatch.setattr("sys.argv", ["m4b"])
        monkeypatch.setattr("main._cmd_menu", lambda a: called.update(yes=True))
        monkeypatch.setattr("main._setup_logging", lambda a: None)
        monkeypatch.setattr("main._handle_dashboard_auto_start", lambda a: None)

        from main import main

        main()
        assert called.get("yes")

    def test_subcommand_dispatches_via_table(self, monkeypatch):
        called = {}
        monkeypatch.setattr("sys.argv", ["m4b", "stack", "stop"])
        monkeypatch.setattr("main._setup_logging", lambda a: None)
        monkeypatch.setattr("main._handle_dashboard_auto_start", lambda a: None)
        monkeypatch.setitem(
            __import__("main")._SUBCOMMAND_DISPATCH,
            "stack",
            lambda a: called.update(yes=True, command=a.command),
        )
        from main import main

        main()
        assert called.get("yes")
        assert called["command"] == "stack"


# ---------------------------------------------------------------------------
# get_active_profiles - real logic, varied inputs
# ---------------------------------------------------------------------------


class TestGetActiveProfiles:
    def test_all_disabled(self):
        from money4band.docker.helper import get_active_profiles

        cfg = {
            "watchtower": {"enabled": False},
            "m4b_dashboard": {"enabled": False},
            "proxies": {"enabled": False},
        }
        assert get_active_profiles(cfg) == []

    def test_all_enabled(self):
        from money4band.docker.helper import get_active_profiles

        cfg = {
            "watchtower": {"enabled": True},
            "m4b_dashboard": {"enabled": True},
            "proxies": {"enabled": True},
        }
        assert get_active_profiles(cfg) == ["monitoring", "proxy"]

    def test_monitoring_only(self):
        from money4band.docker.helper import get_active_profiles

        cfg = {
            "watchtower": {"enabled": True},
            "m4b_dashboard": {"enabled": False},
            "proxies": {"enabled": False},
        }
        assert get_active_profiles(cfg) == ["monitoring"]

    def test_empty_config_defaults_watchtower_on(self):
        """Watchtower defaults to enabled when key is missing entirely."""
        from money4band.docker.helper import get_active_profiles

        assert get_active_profiles({}) == ["monitoring"]

    def test_partial_config_missing_nested_enabled_key(self):
        """A section present but missing 'enabled' falls back to default."""
        from money4band.docker.helper import get_active_profiles

        cfg = {"watchtower": {}, "m4b_dashboard": {}, "proxies": {}}
        # watchtower defaults to True, others default to False
        assert get_active_profiles(cfg) == ["monitoring"]

    def test_profile_order_is_stable(self):
        """Profiles always come out in monitoring -> proxy order."""
        from money4band.docker.helper import get_active_profiles

        cfg = {
            "proxies": {"enabled": True},
            "m4b_dashboard": {"enabled": True},
            "watchtower": {"enabled": True},
        }
        assert get_active_profiles(cfg) == ["monitoring", "proxy"]

    def test_m4b_config_path_resolves_tier_profiles(self):
        """A raw m4b-config PATH must aggregate the folded catalog.

        Regression: a plain load of m4b-config.json yields zero app
        categories, so no tier profile resolves and `compose up` starts
        no earning app at all.
        """
        from money4band.docker.helper import get_active_profiles

        cfg = {
            "apps": {"HONEYGAIN": {"enabled": True}},
            "watchtower": {"enabled": True},
            "proxies": {"enabled": False},
        }
        profiles = get_active_profiles(cfg, "config/m4b-config.json")
        assert "monitoring" in profiles
        # HONEYGAIN is a residential-tier app in the shipped catalog.
        assert "residential" in profiles

    def test_aggregated_dict_resolves_tier_profiles(self):
        from money4band.docker.helper import get_active_profiles

        cfg = {
            "apps": {"myapp": {"enabled": True}},
            "watchtower": {"enabled": False},
            "proxies": {"enabled": False},
        }
        app_cfg = {
            "supported": {
                "active": True,
                "entries": [{"name": "MYAPP", "profile": "datacenter"}],
            }
        }
        assert get_active_profiles(cfg, app_cfg) == ["datacenter"]


# ---------------------------------------------------------------------------
# Entry-point EOF/interrupt handling: main() is what the m4b console
# script calls directly - the guard must live inside it, not only under
# the __main__ block.
# ---------------------------------------------------------------------------


class TestEntryPointGuards:
    def _patch_run(self, monkeypatch, exc):
        def _raise():
            raise exc

        monkeypatch.setattr("main._run_cli", _raise)

    def test_eoferror_exits_1_without_traceback(self, monkeypatch, capsys):
        from main import main

        self._patch_run(monkeypatch, EOFError())
        with pytest.raises(SystemExit) as excinfo:
            main()
        assert excinfo.value.code == 1
        assert "Input closed" in capsys.readouterr().err

    def test_keyboardinterrupt_exits_130(self, monkeypatch, capsys):
        from main import main

        self._patch_run(monkeypatch, KeyboardInterrupt())
        with pytest.raises(SystemExit) as excinfo:
            main()
        assert excinfo.value.code == 130
        assert "Interrupted" in capsys.readouterr().err


def test_default_update_action_is_only_reachable_through_system_info():
    from main import _configured_menu

    installed = [
        {"function": "system_info", "label": "System Info"},
        {"function": "fn_startStack", "label": "Start"},
        {"function": "fn_bye", "label": "Quit"},
    ]
    old_update = {"function": "fn_update", "label": "Check for Money4Band updates"}
    menu = _configured_menu(installed)
    assert menu[:2] == installed[:2]
    assert [item["function"] for item in menu[2:]] == ["fn_import_setup", "fn_bye"]
    assert _configured_menu(menu) == menu
    assert _configured_menu([*installed, old_update]) == menu

    custom_update = {"function": "fn_update", "label": "Release management"}
    custom_menu = _configured_menu([*menu, custom_update])
    assert custom_menu[-2:] == [custom_update, installed[-1]]


@pytest.mark.parametrize("action", ["start", "restart"])
def test_unattended_stack_fails_without_setup(tmp_path, monkeypatch, capsys, action):
    from main import _cmd_stack

    monkeypatch.setattr("main._ensure_user_config", lambda *a: None)
    monkeypatch.setattr("main._has_template_defaults", lambda *a: True)
    with pytest.raises(SystemExit) as exc:
        _cmd_stack(_make_args(tmp_path, extra_argv=["stack", action, "--yes"]))
    assert exc.value.code == 1
    assert "Run 'setup' first" in capsys.readouterr().out


def test_stack_logs_without_env_only_reads_containers_owned_by_installation(
    monkeypatch, tmp_path, capsys
):
    import subprocess

    import main

    monkeypatch.setattr(main, "BASE_DIR", str(tmp_path))
    (tmp_path / ".env.meta").write_text("COMPOSE_PROJECT_NAME=managed\n")
    (tmp_path / "docker-compose.yaml").write_text(
        "services: {app: {cpus: '${MISSING}'}}"
    )
    cid, other, unowned = "a" * 64, "b" * 64, "c" * 64
    calls = []

    def docker(command, **kwargs):
        calls.append(command)
        if command[1] == "ps":
            stdout = (
                f"{cid}\tapp\t{tmp_path}\n"
                f"{other}\tother\t{tmp_path / 'other'}\n"
                f"{unowned}\tunowned\t\n"
            )
        else:
            assert command == ["docker", "logs", "--tail", "9", cid]
            stdout = "fixture log"
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr("shutil.which", lambda _: "docker")
    main._cmd_stack(main._build_parser().parse_args(["stack", "logs", "--tail", "9"]))
    assert len(calls) == 2
    assert "fixture log" in capsys.readouterr().out
    assert not (tmp_path / ".env").exists()
