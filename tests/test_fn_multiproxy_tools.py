"""Tests for money4band.network.proxy_tools - multiproxy utilities."""

from __future__ import annotations

import json
from unittest.mock import patch

from money4band.network.proxy_tools import (
    _install_limits_status_label,
    submenu_multiproxy_tools,
    toggle_install_limits,
    update_multiproxy_instances,
)


class TestToggleInstallLimits:
    def test_toggles_on_to_off(self, tmp_path, capsys):
        cfg = {"settings": {"enforce_install_limits": True}}
        cfg_path = tmp_path / "user-config.json"
        cfg_path.write_text(json.dumps(cfg))

        with patch("builtins.input", return_value=""):
            toggle_install_limits(str(cfg_path))

        result = json.loads(cfg_path.read_text())
        assert result["settings"]["enforce_install_limits"] is False
        captured = capsys.readouterr()
        assert "DISABLED" in captured.out

    def test_toggles_off_to_on(self, tmp_path, capsys):
        cfg = {"settings": {"enforce_install_limits": False}}
        cfg_path = tmp_path / "user-config.json"
        cfg_path.write_text(json.dumps(cfg))

        with patch("builtins.input", return_value=""):
            toggle_install_limits(str(cfg_path))

        result = json.loads(cfg_path.read_text())
        assert result["settings"]["enforce_install_limits"] is True
        captured = capsys.readouterr()
        assert "ENABLED" in captured.out


class TestInstallLimitsStatusLabel:
    def test_enabled_shows_on(self, tmp_path):
        cfg = {"settings": {"enforce_install_limits": True}}
        cfg_path = tmp_path / "user-config.json"
        cfg_path.write_text(json.dumps(cfg))
        label = _install_limits_status_label(str(cfg_path))
        assert "ON" in label

    def test_disabled_shows_off(self, tmp_path):
        cfg = {"settings": {"enforce_install_limits": False}}
        cfg_path = tmp_path / "user-config.json"
        cfg_path.write_text(json.dumps(cfg))
        label = _install_limits_status_label(str(cfg_path))
        assert "OFF" in label

    def test_missing_file_defaults_on(self):
        label = _install_limits_status_label("/nonexistent/user-config.json")
        assert "ON" in label


class TestSubmenuMultiproxyTools:
    def test_returns_menu_items(self, tmp_path):
        cfg = {"settings": {"enforce_install_limits": True}}
        cfg_path = tmp_path / "user-config.json"
        cfg_path.write_text(json.dumps(cfg))
        items = submenu_multiproxy_tools(str(cfg_path))
        assert len(items) >= 2
        labels = [i["label"] for i in items]
        assert any("Update" in l for l in labels)
        assert any("Toggle" in l for l in labels)


class TestUpdateMultiproxyInstances:
    def test_single_proxy_update_restarts_with_enabled_profiles(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.chdir(tmp_path)
        proxies = tmp_path / "proxies.txt"
        proxies.write_text("socks5://fixture-user:fixture-secret@localhost:9050\n")
        user_cfg = tmp_path / "user-config.json"
        user_cfg.write_text(
            json.dumps({"apps": {"probe": {"enabled": True}}, "proxies": {}})
        )
        catalog = {
            "supported": {
                "active": True,
                "entries": [
                    {
                        "name": "PROBE",
                        "profile": "universal",
                        "compose_config_proxy": {"network_mode": "service:proxy"},
                    }
                ],
            }
        }
        m4b_cfg = tmp_path / "m4b-config.json"
        m4b_cfg.write_text("{}")
        prefix = "money4band.network.proxy_tools"
        with (
            patch(f"{prefix}.ask_question_yn", return_value=True),
            patch(f"{prefix}.validate_proxy_list", return_value=[]),
            patch(f"{prefix}.prepare_stack_files"),
            patch(
                "money4band.core.loader.load_app_config_with_overlays",
                return_value=catalog,
            ),
            patch(f"{prefix}.start_all_stacks", return_value=False) as start,
        ):
            update_multiproxy_instances(
                proxies_file=str(proxies),
                user_config_path=str(user_cfg),
                m4b_config_path=str(m4b_cfg),
            )
        assert start.call_args.kwargs["profiles"] == (
            "monitoring",
            "proxy",
            "universal",
        )
        output = capsys.readouterr().out
        assert "stack startup failed" in output
        assert "fixture-secret" not in output

    @patch("money4band.network.proxy_tools.ask_question_yn", return_value=False)
    @patch("builtins.input", return_value="")
    def test_user_cancels(self, _inp, _ask, capsys):
        update_multiproxy_instances()
        captured = capsys.readouterr()
        assert "canceled" in captured.out.lower()

    @patch("money4band.network.proxy_tools.ask_question_yn", return_value=True)
    def test_missing_proxies_file(self, _ask, capsys):
        update_multiproxy_instances(proxies_file="/nonexistent/proxies.txt")
        captured = capsys.readouterr()
        assert "not found" in captured.out.lower()

    def test_proxy_replacement_keeps_route_files_until_preparation_succeeds(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.chdir(tmp_path)
        proxies = tmp_path / "proxies.txt"
        proxies.write_text("socks5://new-main:9050\nsocks5://new-child:9050\n")
        user_cfg = tmp_path / "user-config.json"
        saved = '{"proxies": {"url": "socks5://previous:9050", "enabled": true}, "apps": {}}'
        user_cfg.write_text(saved)
        project = tmp_path / "m4b-config.json"
        project.write_text("{}")
        instance = tmp_path / "instances" / "child"
        instance.mkdir(parents=True)
        existing = instance / "user-config.json"
        existing.write_text(saved)

        prefix = "money4band.network.proxy_tools"
        with (
            patch(f"{prefix}.ask_question_yn", return_value=True),
            patch(f"{prefix}.validate_proxy_list", return_value=[]),
            patch(
                f"{prefix}.prepare_stack_files",
                side_effect=ValueError("test rejection"),
            ) as prepare,
            patch(f"{prefix}.start_all_stacks") as start,
        ):
            update_multiproxy_instances(
                proxies_file=str(proxies),
                instances_dir=str(instance.parent),
                user_config_path=str(user_cfg),
                m4b_config_path=str(project),
                app_config_path=str(project),
            )
        assert prepare.call_args.args[2]["proxies"]["urls"] == [
            "socks5://new-child:9050",
            "socks5://new-main:9050",
        ]
        start.assert_not_called()
        assert user_cfg.read_text() == saved
        assert existing.read_text() == saved
        assert "test rejection" in capsys.readouterr().out
