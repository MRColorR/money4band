"""Tests for centralised DNS configuration and system info dashboard."""

import copy
import json
import os
from unittest.mock import patch

import pytest

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_M4B_CONFIG = {
    "project": {"project_version": "5.0.0"},
    "system": {
        "dns": {
            "available_modes": [
                "default",
                "cloudflare",
                "cloudflare-security",
                "google",
                "quad9",
                "quad9-unfiltered",
                "opendns",
                "dns4eu",
                "dns4eu-unfiltered",
                "custom",
            ],
            "presets": {
                "cloudflare": ["1.1.1.1", "1.0.0.1"],
                "cloudflare-security": ["1.1.1.2", "1.0.0.2"],
                "google": ["8.8.8.8", "8.8.4.4"],
                "quad9": ["9.9.9.9", "149.112.112.112"],
                "quad9-unfiltered": ["9.9.9.10", "149.112.112.10"],
                "opendns": ["208.67.222.222", "208.67.220.220"],
                "dns4eu": ["86.54.11.1"],
                "dns4eu-unfiltered": ["86.54.11.100"],
            },
            "default_servers": ["1.1.1.1", "8.8.8.8"],
        },
        "default_docker_platform": "linux/amd64",
        "arch_map": {"amd64": "amd64"},
        "os_map": {"linux": "Linux"},
    },
    "resource_profiles": {
        "profiles": {
            "standard": {"description": "Standard", "cpu_pct": 0.60, "ram_pct": 0.40},
        },
    },
}

_APP_CONFIG = {
    "supported": {
        "active": True,
        "entries": [
            {
                "name": "TESTAPP",
                "dashboard": "https://example.com",
                "referrals": [
                    {"url": "https://example.com", "contributor": "MRColorR"}
                ],
                "compose_config": {
                    "container_name": "test",
                    "image": "test:latest",
                    "restart": "always",
                },
                "compose_config_proxy": {},
                "flags": {},
                "install_limit": -1,
                "profile": "residential",
            }
        ],
    }
}

_USER_CONFIG = {
    "device_info": {
        "os_type": "Linux",
        "detected_architecture": "amd64",
        "detected_docker_arch": "amd64",
    },
    "apps": {"testapp": {"enabled": True, "docker_platform": "linux/amd64"}},
    "m4b_dashboard": {"enabled": False},
    "watchtower": {"enabled": True},
    "proxies": {"enabled": False},
    "notifications": {"enabled": False},
    "resource_limits": {},
    "settings": {
        "setup_completed": True,
        "resource_profile": "standard",
        "dns_mode": "default",
        "dns_servers": ["1.1.1.1", "8.8.8.8"],
        "enforce_install_limits": True,
    },
    "compose_config_common": {
        "network": {"driver": "bridge", "subnet": "172.20.0.0", "netmask": "16"},
    },
}


def test_system_info_uses_the_effective_catalog_for_counts(
    tmp_path, monkeypatch, capsys
):
    from money4band.system.info import main

    project = tmp_path / "m4b-config.json"
    project.write_text(json.dumps(_M4B_CONFIG), encoding="utf-8")
    user = tmp_path / "custom.json"
    settings = copy.deepcopy(_USER_CONFIG)
    settings["apps"].update(
        {"retired": {"enabled": True}, "removed": {"enabled": True}}
    )
    user.write_text(json.dumps(settings), encoding="utf-8")
    catalog = copy.deepcopy(_APP_CONFIG)
    catalog["supported"]["entries"].append(
        {"name": "RETIRED", "app_details": {"status": "retired"}}
    )
    calls = []

    def effective(path, user_config_path=None):
        calls.append((path, user_config_path))
        return catalog

    monkeypatch.setattr(
        "money4band.core.loader.load_app_config_with_overlays", effective
    )
    monkeypatch.setattr(
        "money4band.system.info.check_for_update", lambda *_, **_options: None
    )
    monkeypatch.setattr("money4band.system.info.shutil.which", lambda *_: None)
    monkeypatch.setattr("money4band.system.info.cls", lambda: None)
    monkeypatch.setattr("builtins.input", lambda *_: "b")
    main(str(project), str(project), str(user))

    output = capsys.readouterr().out
    assert calls == [(str(project), str(user))]
    assert "1/1" in output and "Active:" in output and "testapp" in output
    assert "retired, removed" in output


# ---------------------------------------------------------------------------
# DNS config read/write
# ---------------------------------------------------------------------------


class TestDNSConfig:
    def test_get_dns_config_default(self):
        from money4band.system.info import get_dns_config

        usr = copy.deepcopy(_USER_CONFIG)
        dns = get_dns_config(usr)
        assert dns["mode"] == "default"
        assert "1.1.1.1" in dns["servers"]

    def test_get_dns_config_missing_returns_default(self):
        from money4band.system.info import get_dns_config

        usr = {}
        dns = get_dns_config(usr)
        assert dns["mode"] == "default"

    def test_set_dns_mode_custom(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        set_dns_mode(
            str(m4b_path), str(usr_path), "custom", ["9.9.9.9", "149.112.112.112"]
        )

        result = json.loads(usr_path.read_text())
        assert result["settings"]["dns_mode"] == "custom"
        assert result["settings"]["dns_servers"] == ["9.9.9.9", "149.112.112.112"]

    def test_set_dns_mode_default(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr = copy.deepcopy(_USER_CONFIG)
        usr["settings"]["dns_mode"] = "custom"
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(usr))

        set_dns_mode(str(m4b_path), str(usr_path), "default")

        result = json.loads(usr_path.read_text())
        assert result["settings"]["dns_mode"] == "default"

    def test_set_dns_mode_invalid_raises(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with pytest.raises(ValueError, match="Invalid DNS mode"):
            set_dns_mode(str(m4b_path), str(usr_path), "invalid")

    def test_set_dns_mode_rejects_invalid_ipv4(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with pytest.raises(ValueError, match="Invalid IPv4"):
            set_dns_mode(str(m4b_path), str(usr_path), "custom", ["not-an-ip"])

    def test_set_dns_mode_rejects_partial_bad_list(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with pytest.raises(ValueError, match="999.999.999.999"):
            set_dns_mode(
                str(m4b_path), str(usr_path), "custom", ["1.1.1.1", "999.999.999.999"]
            )

    def test_set_dns_mode_rejects_empty_string(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with pytest.raises(ValueError, match="Invalid IPv4"):
            set_dns_mode(str(m4b_path), str(usr_path), "custom", [""])

    def test_set_dns_mode_rejects_hostname(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with pytest.raises(ValueError, match="Invalid IPv4"):
            set_dns_mode(str(m4b_path), str(usr_path), "custom", ["dns.google.com"])

    def test_set_dns_mode_accepts_valid_ips(self, tmp_path):
        from money4band.system.info import set_dns_mode

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        set_dns_mode(
            str(m4b_path), str(usr_path), "custom", ["8.8.4.4", "208.67.222.222"]
        )

        result = json.loads(usr_path.read_text())
        assert result["settings"]["dns_servers"] == ["8.8.4.4", "208.67.222.222"]


# ---------------------------------------------------------------------------
# IPv4 validation unit tests
# ---------------------------------------------------------------------------


class TestIPv4Validation:
    @pytest.mark.parametrize(
        "ip",
        [
            "1.1.1.1",
            "8.8.8.8",
            "0.0.0.0",
            "255.255.255.255",
            "192.168.1.1",
            "10.0.0.1",
            "172.16.0.1",
            "127.0.0.1",
        ],
    )
    def test_valid_ipv4(self, ip):
        from money4band.system.info import is_valid_ipv4

        assert is_valid_ipv4(ip) is True

    @pytest.mark.parametrize(
        "ip",
        [
            "",
            "not-an-ip",
            "256.1.1.1",
            "1.2.3.4.5",
            "1.2.3",
            "1.2.3.999",
            "dns.google.com",
            "::1",
            "2001:4860:4860::8888",
            "1.1.1.1:53",
            " 1.1.1.1",
            "1.1.1.1 ",
            "abc",
        ],
    )
    def test_invalid_ipv4(self, ip):
        from money4band.system.info import is_valid_ipv4

        assert is_valid_ipv4(ip) is False


# ---------------------------------------------------------------------------
# compose_builder DNS injection
# ---------------------------------------------------------------------------


class TestComposeDNSInjection:
    def _assemble(self, m4b_config, tmp_path, user_config=None):
        """Helper: run assemble_docker_compose with given configs."""
        from money4band.docker.compose_builder import assemble_docker_compose

        app_cfg = copy.deepcopy(_APP_CONFIG)
        usr_cfg = copy.deepcopy(user_config or _USER_CONFIG)
        output = str(tmp_path / "docker-compose.yaml")

        with (
            patch(
                "money4band.docker.compose_builder.check_img_arch_support",
                return_value=True,
            ),
            patch(
                "money4band.docker.compose_builder.get_compatible_tag",
                return_value=None,
            ),
            patch("money4band.docker.compose_builder.show_spinner"),
        ):
            files = assemble_docker_compose(
                m4b_config,
                app_cfg,
                usr_cfg,
                compose_output_path=output,
                is_main_instance=False,
            )
        return files

    def test_default_mode_strips_dns(self, tmp_path):
        """When mode=default, no 'dns' key should appear in services."""
        import yaml

        cfg = copy.deepcopy(_M4B_CONFIG)
        usr = copy.deepcopy(_USER_CONFIG)
        usr["settings"]["dns_mode"] = "default"
        files = self._assemble(cfg, tmp_path, user_config=usr)

        with open(files[0]) as f:
            compose = yaml.safe_load(f)
        for svc_name, svc in compose["services"].items():
            assert "dns" not in svc, f"Service '{svc_name}' should not have dns key"

    def test_custom_mode_injects_dns(self, tmp_path):
        """When mode=custom, every service should have the configured DNS servers."""
        import yaml

        cfg = copy.deepcopy(_M4B_CONFIG)
        usr = copy.deepcopy(_USER_CONFIG)
        usr["settings"]["dns_mode"] = "custom"
        usr["settings"]["dns_servers"] = ["9.9.9.9"]
        files = self._assemble(cfg, tmp_path, user_config=usr)

        with open(files[0]) as f:
            compose = yaml.safe_load(f)
        for svc_name, svc in compose["services"].items():
            assert svc.get("dns") == ["9.9.9.9"], (
                f"Service '{svc_name}' should have custom DNS"
            )

    def test_custom_mode_multiple_servers(self, tmp_path):
        import yaml

        servers = ["1.1.1.1", "8.8.8.8", "9.9.9.9"]
        cfg = copy.deepcopy(_M4B_CONFIG)
        usr = copy.deepcopy(_USER_CONFIG)
        usr["settings"]["dns_mode"] = "custom"
        usr["settings"]["dns_servers"] = servers
        files = self._assemble(cfg, tmp_path, user_config=usr)

        with open(files[0]) as f:
            compose = yaml.safe_load(f)
        for svc in compose["services"].values():
            assert svc["dns"] == servers


# ---------------------------------------------------------------------------
# No hardcoded DNS in catalog bundles
# ---------------------------------------------------------------------------


class TestNoHardcodedDNS:
    def test_no_dns_in_app_entries(self):
        """No app or sidecar compose_config should have a hardcoded dns field."""
        from money4band.core.loader import load_app_config_with_overlays

        config_path = os.path.join(
            os.path.dirname(__file__), "..", "config", "m4b-config.json"
        )
        app_config = load_app_config_with_overlays(config_path)

        for category in app_config.values():
            if not isinstance(category, dict):
                continue
            for entry in category.get("entries", []):
                cc = entry.get("compose_config", {})
                assert "dns" not in cc, (
                    f"{entry['name']} compose_config should not have hardcoded dns"
                )

        # Addons: standalone bundles with parent_id.
        for addon in app_config.get("addons", []):
            acc = addon.get("compose_config", {})
            assert "dns" not in acc, (
                f"{addon['name']} addon compose_config should not have hardcoded dns"
            )

    def test_no_dns_in_proxy_template(self):
        """The proxy service template should not have hardcoded dns."""
        template_path = os.path.join(
            os.path.dirname(__file__), "..", "template", "user-config.json"
        )
        with open(template_path) as f:
            user_cfg = json.load(f)

        proxy = user_cfg.get("compose_config_common", {}).get("proxy_service", {})
        assert "dns" not in proxy, (
            "proxy_service template should not have hardcoded dns"
        )


# ---------------------------------------------------------------------------
# System info dashboard (smoke test)
# ---------------------------------------------------------------------------


class TestSystemInfo:
    def test_show_system_info_runs(self, capsys):
        """show_system_info should print without error."""
        from money4band.system.info import show_system_info

        cfg = copy.deepcopy(_M4B_CONFIG)
        app_cfg = copy.deepcopy(_APP_CONFIG)
        usr_cfg = copy.deepcopy(_USER_CONFIG)

        with (
            patch("money4band.system.info.check_for_update", return_value=None),
            patch(
                "money4band.system.info.detector.get_system_memory_and_cores",
                return_value=(8192, 4),
            ),
            patch(
                "money4band.docker.compose_builder.get_compose_files", return_value=[]
            ),
        ):
            show_system_info(cfg, app_cfg, usr_cfg)

        captured = capsys.readouterr()
        assert "System Information" in captured.out
        assert "v5.0.0" in captured.out
        assert "DNS" in captured.out
        assert "default" in captured.out

    def test_show_system_info_custom_dns(self, capsys):
        from money4band.system.info import show_system_info

        cfg = copy.deepcopy(_M4B_CONFIG)
        app_cfg = copy.deepcopy(_APP_CONFIG)
        usr_cfg = copy.deepcopy(_USER_CONFIG)
        usr_cfg["settings"]["dns_mode"] = "custom"
        usr_cfg["settings"]["dns_servers"] = ["9.9.9.9"]

        with (
            patch("money4band.system.info.check_for_update", return_value=None),
            patch(
                "money4band.system.info.detector.get_system_memory_and_cores",
                return_value=(8192, 4),
            ),
            patch(
                "money4band.docker.compose_builder.get_compose_files", return_value=[]
            ),
        ):
            show_system_info(cfg, app_cfg, usr_cfg)

        captured = capsys.readouterr()
        assert "custom" in captured.out
        assert "9.9.9.9" in captured.out

    def test_show_system_info_update_available(self, capsys):
        from money4band.system.info import show_system_info

        cfg = copy.deepcopy(_M4B_CONFIG)
        app_cfg = copy.deepcopy(_APP_CONFIG)
        usr_cfg = copy.deepcopy(_USER_CONFIG)

        with (
            patch("money4band.system.info.check_for_update", return_value="6.0.0"),
            patch(
                "money4band.system.info.detector.get_system_memory_and_cores",
                return_value=(8192, 4),
            ),
            patch(
                "money4band.docker.compose_builder.get_compose_files", return_value=[]
            ),
        ):
            show_system_info(cfg, app_cfg, usr_cfg)

        captured = capsys.readouterr()
        assert "6.0.0" in captured.out
        assert "available" in captured.out

    def test_show_system_info_reports_failed_update_check(self, capsys):
        from money4band.system.info import show_system_info
        from money4band.updater import UpdateCheckError

        with (
            patch(
                "money4band.system.info.check_for_update",
                side_effect=UpdateCheckError("GitHub API rate limit reached."),
            ),
            patch(
                "money4band.system.info.detector.get_system_memory_and_cores",
                return_value=(8192, 4),
            ),
            patch(
                "money4band.docker.compose_builder.get_compose_files", return_value=[]
            ),
        ):
            show_system_info(_M4B_CONFIG, _APP_CONFIG, _USER_CONFIG)

        output = capsys.readouterr().out
        assert "GitHub API rate limit reached" in output
        assert "up to date" not in output

    def test_show_system_info_docker_installed(self, capsys):
        """When docker is installed and running, multiarch info is shown."""
        from money4band.system.info import show_system_info

        cfg = copy.deepcopy(_M4B_CONFIG)
        app_cfg = copy.deepcopy(_APP_CONFIG)
        usr_cfg = copy.deepcopy(_USER_CONFIG)

        with (
            patch("money4band.system.info.check_for_update", return_value=None),
            patch(
                "money4band.system.info.detector.get_system_memory_and_cores",
                return_value=(16384, 8),
            ),
            patch(
                "money4band.system.info.shutil.which", return_value="/usr/bin/docker"
            ),
            patch(
                "money4band.docker.helper.is_docker_daemon_running", return_value=True
            ),
            patch(
                "money4band.docker.helper.is_multiarch_emulation_available",
                return_value=True,
            ),
            patch(
                "money4band.docker.compose_builder.get_compose_files",
                return_value=["compose.yml", "compose.service.yml"],
            ),
        ):
            show_system_info(cfg, app_cfg, usr_cfg)

        captured = capsys.readouterr()
        assert "Docker installed" in captured.out
        assert "Docker running" in captured.out
        assert "Multiarch" in captured.out
        # v5.0 prints the resolved compose file name(s); no more layered/monolithic label.
        assert "Compose" in captured.out

    def test_show_system_info_dashboard_enabled(self, capsys):
        from money4band.system.info import show_system_info

        cfg = copy.deepcopy(_M4B_CONFIG)
        app_cfg = copy.deepcopy(_APP_CONFIG)
        usr_cfg = copy.deepcopy(_USER_CONFIG)
        usr_cfg["m4b_dashboard"]["enabled"] = True
        usr_cfg["proxies"]["enabled"] = True

        with (
            patch("money4band.system.info.check_for_update", return_value=None),
            patch(
                "money4band.system.info.detector.get_system_memory_and_cores",
                return_value=(8192, 4),
            ),
            patch(
                "money4band.docker.compose_builder.get_compose_files", return_value=[]
            ),
        ):
            show_system_info(cfg, app_cfg, usr_cfg)

        captured = capsys.readouterr()
        assert "enabled" in captured.out


class TestShowDnsStatus:
    def test_default_mode(self, capsys):
        from money4band.system.info import show_dns_status

        usr = copy.deepcopy(_USER_CONFIG)
        show_dns_status(usr)
        captured = capsys.readouterr()
        assert "default" in captured.out
        assert "host default" in captured.out

    def test_custom_mode_shows_servers(self, capsys):
        from money4band.system.info import show_dns_status

        usr = copy.deepcopy(_USER_CONFIG)
        usr["settings"]["dns_mode"] = "custom"
        usr["settings"]["dns_servers"] = ["9.9.9.9", "1.0.0.1"]
        show_dns_status(usr)
        captured = capsys.readouterr()
        assert "custom" in captured.out
        assert "9.9.9.9" in captured.out


class TestComposeRegenReminder:
    def test_prints_reminder(self, capsys, monkeypatch):
        from money4band.system.info import compose_regen_reminder

        monkeypatch.setattr("builtins.input", lambda _: "")
        compose_regen_reminder()
        captured = capsys.readouterr()
        assert "regenerat" in captured.out.lower()


# ---------------------------------------------------------------------------
# CLI subcommand wiring
# ---------------------------------------------------------------------------


class TestCLISubcommands:
    def test_info_subcommand_parses(self):
        from main import _build_parser

        args = _build_parser().parse_args(["info"])
        assert args.command == "info"

    def test_dns_subcommand_parses(self):
        from main import _build_parser

        args = _build_parser().parse_args(["dns"])
        assert args.command == "dns"

    def test_dns_set_custom_parses(self):
        from main import _build_parser

        args = _build_parser().parse_args(
            ["dns", "set", "custom", "--servers", "9.9.9.9,149.112.112.112"]
        )
        assert args.command == "dns"
        assert args.dns_action == "set"
        assert args.mode == "custom"
        assert args.servers == "9.9.9.9,149.112.112.112"

    def test_dns_set_default_parses(self):
        from main import _build_parser

        args = _build_parser().parse_args(["dns", "set", "default"])
        assert args.command == "dns"
        assert args.dns_action == "set"
        assert args.mode == "default"


# ---------------------------------------------------------------------------
# dns_interactive - covering lines 85-122
# ---------------------------------------------------------------------------


class TestDnsInteractive:
    def test_empty_input_sets_default(self, tmp_path):
        """Empty input at the prompt should set DNS to 'default' mode."""
        from money4band.system.info import dns_interactive

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with patch("builtins.input", side_effect=["", ""]):
            dns_interactive(str(m4b_path), str(usr_path))

        result = json.loads(usr_path.read_text())
        assert result["settings"]["dns_mode"] == "default"

    def test_valid_custom_servers_persist(self, tmp_path):
        """Entering valid IPs stores them as custom DNS mode."""
        from money4band.system.info import dns_interactive

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with patch("builtins.input", side_effect=["9.9.9.9, 1.0.0.1", ""]):
            dns_interactive(str(m4b_path), str(usr_path))

        result = json.loads(usr_path.read_text())
        assert result["settings"]["dns_mode"] == "custom"
        assert result["settings"]["dns_servers"] == ["9.9.9.9", "1.0.0.1"]

    def test_invalid_ip_retries_then_accepts_valid(self, tmp_path, capsys):
        """Invalid IP is rejected with an error, then valid input is accepted."""
        from money4band.system.info import dns_interactive

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(copy.deepcopy(_USER_CONFIG)))

        with patch("builtins.input", side_effect=["bad.ip", "8.8.4.4", ""]):
            dns_interactive(str(m4b_path), str(usr_path))

        captured = capsys.readouterr()
        assert "Invalid" in captured.out
        result = json.loads(usr_path.read_text())
        assert result["settings"]["dns_mode"] == "custom"
        assert result["settings"]["dns_servers"] == ["8.8.4.4"]

    def test_shows_current_custom_hint(self, tmp_path, capsys):
        """When current mode is custom, the hint shows current custom servers."""
        from money4band.system.info import dns_interactive

        m4b_path = tmp_path / "m4b-config.json"
        m4b_path.write_text(json.dumps(copy.deepcopy(_M4B_CONFIG)))
        usr = copy.deepcopy(_USER_CONFIG)
        usr["settings"]["dns_mode"] = "custom"
        usr["settings"]["dns_servers"] = ["1.2.3.4"]
        usr_path = tmp_path / "user-config.json"
        usr_path.write_text(json.dumps(usr))

        with patch("builtins.input", side_effect=["", ""]):
            dns_interactive(str(m4b_path), str(usr_path))

        captured = capsys.readouterr()
        assert "1.2.3.4" in captured.out


# ---------------------------------------------------------------------------
# system_info.main() - covering lines 282-301
# ---------------------------------------------------------------------------


class TestSystemInfoMain:
    @patch("money4band.system.info.resolve_catalog_config")
    @patch("money4band.system.info.dns_interactive")
    @patch("money4band.system.info.show_system_info")
    @patch("money4band.system.info.load_json_config")
    @patch("money4band.system.info.cls")
    def test_d_choice_opens_dns(self, _cls, mock_load, mock_show, mock_dns, _catalog):
        """Selecting 'd' should invoke dns_interactive, then 'b' exits."""
        from money4band.system.info import main

        mock_load.return_value = copy.deepcopy(_M4B_CONFIG)
        with patch("builtins.input", side_effect=["d", "b"]):
            main("app.json", "m4b.json", "user.json")
        mock_dns.assert_called_once_with("m4b.json", "user.json")

    @patch("money4band.system.info.resolve_catalog_config")
    @patch("money4band.system.info.show_system_info")
    @patch("money4band.system.info.load_json_config")
    @patch("money4band.system.info.cls")
    def test_b_choice_returns(self, _cls, mock_load, mock_show, _catalog):
        """Selecting 'b' should exit the menu loop."""
        from money4band.system.info import main

        mock_load.return_value = copy.deepcopy(_M4B_CONFIG)
        with patch("builtins.input", return_value="b"):
            main("app.json", "m4b.json", "user.json")
        # Should only display once then exit
        mock_show.assert_called_once()
