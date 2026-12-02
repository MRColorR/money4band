"""Verify that deployment policy stops M4B before it changes a stack."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from money4band.docker.compose_builder import assemble_docker_compose
from money4band.docker.start import start_all_stacks

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config():
    m4b = json.loads((ROOT / "config/m4b-config.json").read_text(encoding="utf-8"))
    user = json.loads((ROOT / "template/user-config.json").read_text(encoding="utf-8"))
    catalog = {
        "supported": {
            "active": True,
            "entries": [
                json.loads(
                    (ROOT / f"config/catalog/supported/{app}.json").read_text(
                        encoding="utf-8"
                    )
                )
                for app in ("HONEYGAIN", "BITPING")
            ],
        }
    }
    user["apps"] = {name: {"enabled": True} for name in ("honeygain", "bitping")}
    user["proxies"] = {"enabled": True, "url": "socks5://example.invalid:1080"}
    user["watchtower"]["enabled"] = False
    return m4b, catalog, user


@pytest.mark.parametrize("enforce_limits", [True, False])
def test_builder_rejects_mixed_plan_before_registry_or_write(
    config, enforce_limits, tmp_path, monkeypatch
):
    m4b, catalog, user = config
    user["settings"]["enforce_install_limits"] = enforce_limits
    original = deepcopy(user)
    compose = tmp_path / "docker-compose.yaml"
    compose.write_text("services: {}", encoding="utf-8")
    registry = Mock(return_value=True)
    monkeypatch.setattr(
        "money4band.docker.compose_builder.check_img_arch_support", registry
    )
    with pytest.raises(ValueError, match="HONEYGAIN") as error:
        assemble_docker_compose(m4b, catalog, user, str(compose))
    assert "example.invalid" not in str(error.value)
    assert "honeygain.com/terms" in str(error.value)
    assert "BITPING" not in str(error.value)
    assert compose.read_text(encoding="utf-8") == "services: {}"
    assert user == original
    registry.assert_not_called()


@pytest.mark.parametrize("proxy_enabled", [True, False])
def test_builder_preserves_eligible_routes(
    config, proxy_enabled, tmp_path, monkeypatch
):
    m4b, catalog, user = config
    user["proxies"]["enabled"] = proxy_enabled
    user["apps"]["honeygain"]["enabled"] = not proxy_enabled
    monkeypatch.setattr(
        "money4band.docker.compose_builder.check_img_arch_support",
        Mock(return_value=True),
    )
    output = tmp_path / "docker-compose.yaml"
    assemble_docker_compose(m4b, catalog, user, str(output))
    services = yaml.safe_load(output.read_text(encoding="utf-8"))["services"]
    assert ("honeygain" in services) is (not proxy_enabled)
    assert (services["bitping"].get("network_mode") == "service:proxy") is proxy_enabled


def _saved_proxy_stack(path, *, profiles=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            {
                "services": {
                    "proxy": {},
                    "honeygain": {
                        "network_mode": "service:proxy",
                        "profiles": list(profiles),
                    },
                }
            }
        ),
        encoding="utf-8",
    )


def test_saved_instance_blocks_all_stack_start_before_docker(
    config, tmp_path, monkeypatch
):
    _, catalog, _ = config
    instance_root = tmp_path / "instances"
    saved = instance_root / "saved-a"
    _saved_proxy_stack(saved / "docker-compose.yaml")
    (saved / "app-config.json").write_text(
        json.dumps({"supported": {"active": True, "entries": []}}), encoding="utf-8"
    )
    main = tmp_path / "docker-compose.yaml"
    main.write_text("services: {}", encoding="utf-8")
    docker = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr("money4band.docker.start.subprocess.run", docker)
    monkeypatch.setattr("money4band.docker.start.time.sleep", Mock())
    with pytest.raises(ValueError, match="saved-a.*HONEYGAIN"):
        start_all_stacks(
            str(main),
            instances_dir=str(instance_root),
            skip_questions=True,
            policy_catalog=catalog,
        )
    docker.assert_not_called()


def test_preflight_honors_inactive_profiles_and_compose_profiles(
    config, tmp_path, monkeypatch
):
    from money4band.docker.preflight import check_saved_proxy_policy

    _, catalog, _ = config
    path = tmp_path / "docker-compose.yaml"
    _saved_proxy_stack(path, profiles=("residential",))
    monkeypatch.delenv("COMPOSE_PROFILES", raising=False)
    check_saved_proxy_policy(catalog, path, ("datacenter",))
    monkeypatch.setenv("COMPOSE_PROFILES", "residential")
    with pytest.raises(ValueError, match="HONEYGAIN"):
        check_saved_proxy_policy(catalog, path, ("datacenter",))


def test_api_restart_denies_plan_before_stopping_or_generating(
    config, tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    from money4band.api import _deps, server

    _, catalog, user = config
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "user.json"
    path.write_text(json.dumps(user), encoding="utf-8")
    monkeypatch.setattr(
        _deps, "_paths", _deps.ConfigPaths(user_config=str(path), app_config="catalog")
    )
    monkeypatch.setattr(server, "_api_key", "test-policy-key")
    monkeypatch.setattr(
        "money4band.core.loader.load_app_config_with_overlays",
        Mock(return_value=catalog),
    )
    stop = Mock(return_value=True)
    generate = Mock()
    start = Mock(return_value=True)
    monkeypatch.setattr("money4band.docker.stop.stop_all_stacks", stop)
    monkeypatch.setattr("money4band.docker.start.start_all_stacks", start)
    monkeypatch.setattr("money4band.api.router_stack._regenerate_stack_files", generate)
    response = TestClient(server.app).post(
        "/api/stack/restart", headers={"Authorization": "Bearer test-policy-key"}
    )
    assert response.status_code == 409
    assert "HONEYGAIN" in response.json()["detail"]
    assert "example.invalid" not in response.json()["detail"]
    stop.assert_not_called()
    generate.assert_not_called()
    start.assert_not_called()


def test_dashboard_cannot_restart_a_blocked_proxied_container(config, monkeypatch):
    from fastapi.testclient import TestClient

    from money4band.api import _deps, server

    _, catalog, _ = config
    monkeypatch.setattr(_deps, "_paths", _deps.ConfigPaths(app_config="catalog"))
    monkeypatch.setattr(server, "_api_key", "test-policy-key")
    monkeypatch.setattr(
        "money4band.core.loader.load_app_config_with_overlays",
        Mock(return_value=catalog),
    )
    inspect = subprocess.CompletedProcess(
        [],
        0,
        '{"id":"app-id","service":"honeygain","project":"m4b","mode":"container:proxy-id"}',
        "",
    )
    proxy = subprocess.CompletedProcess(
        [], 0, '{"id":"proxy-id","service":"proxy","project":"m4b","mode":"bridge"}', ""
    )
    docker = AsyncMock(side_effect=[inspect, proxy])
    monkeypatch.setattr(server, "_run_docker", docker)
    response = TestClient(server.app).post(
        "/api/action/box_honeygain/restart",
        headers={"Authorization": "Bearer test-policy-key"},
    )
    assert response.status_code == 409
    assert "HONEYGAIN" in response.json()["detail"]
    assert all(call.args[0] == "inspect" for call in docker.await_args_list)


def test_proxy_replacement_checks_policy_before_stopping(config, tmp_path, monkeypatch):
    from money4band.network import proxy_tools

    _, catalog, user = config
    user["proxies"]["enabled"] = False
    config_path = tmp_path / "user.json"
    config_path.write_text(json.dumps(user), encoding="utf-8")
    proxies = tmp_path / "proxies.txt"
    proxies.write_text("socks5://example.invalid:1080\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(proxy_tools, "ask_question_yn", Mock(return_value=True))
    for symbol in (
        "stop_all_stacks",
        "start_all_stacks",
        "write_json",
        "assemble_docker_compose",
    ):
        monkeypatch.setattr(proxy_tools, symbol, Mock())
    monkeypatch.setattr(
        proxy_tools,
        "validate_proxy_list",
        Mock(return_value=[{"valid": True, "reachable": True}]),
    )
    monkeypatch.setattr(
        "money4band.core.loader.load_app_config_with_overlays",
        Mock(return_value=catalog),
    )
    proxy_tools.update_multiproxy_instances(
        str(proxies), user_config_path=str(config_path)
    )
    proxy_tools.stop_all_stacks.assert_not_called()
    proxy_tools.start_all_stacks.assert_not_called()
    proxy_tools.write_json.assert_not_called()
    proxy_tools.assemble_docker_compose.assert_not_called()


def test_generate_checks_later_instance_before_backing_up_or_writing(
    config, tmp_path, monkeypatch
):
    from money4band.docker import generator

    m4b, catalog, user = config
    paths = [tmp_path / name for name in ("catalog.json", "m4b.json", "user.json")]
    user["proxies"]["enabled"] = False
    for path, data in zip(paths, (catalog, m4b, user), strict=True):
        path.write_text(json.dumps(data), encoding="utf-8")
    instance = tmp_path / "m4b_proxy_instances" / "proxy-a"
    instance.mkdir(parents=True)
    user["proxies"]["enabled"] = True
    (instance / "user-config.json").write_text(json.dumps(user), encoding="utf-8")
    old_catalog = deepcopy(catalog)
    del old_catalog["supported"]["entries"][0]["app_details"]
    (instance / "app-config.json").write_text(json.dumps(old_catalog), encoding="utf-8")
    compose = tmp_path / "docker-compose.yaml"
    compose.write_text("services: {}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("money4band.ui.prompt.ask_question_yn", Mock(return_value=True))
    monkeypatch.setattr("money4band.ui.prompt.pause", Mock())
    monkeypatch.setattr(
        generator.subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], 0, "", "")),
    )
    monkeypatch.setattr(generator, "assemble_docker_compose", Mock())
    monkeypatch.setattr(generator, "generate_env_file", Mock())
    monkeypatch.setattr("money4band.ui.summary.generate_setup_summary", Mock())
    assert generator.main(*(str(path) for path in paths)) is False
    assert not (tmp_path / ".backup").exists()
    assert compose.read_text(encoding="utf-8") == "services: {}"
    generator.assemble_docker_compose.assert_not_called()


def test_preflight_cli_does_not_initialize_runtime_or_write_files(
    config, tmp_path, monkeypatch, capsys
):
    import shutil
    import sys

    import main

    _, _, user = config
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    user_path = config_dir / "user-config.json"
    user_path.write_text(json.dumps(user), encoding="utf-8")
    original = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["m4b", "--config-dir", str(config_dir), "stack", "preflight"]
    )
    monkeypatch.setattr(
        main, "_setup_logging", Mock(side_effect=AssertionError("setup logging"))
    )
    monkeypatch.setattr(
        main,
        "_handle_dashboard_auto_start",
        Mock(side_effect=AssertionError("start dashboard")),
    )
    monkeypatch.setattr(
        "money4band.apps.sources.RemoteSource.load",
        Mock(side_effect=AssertionError("catalog fetch")),
    )
    monkeypatch.setattr(
        main,
        "_initialize_bundled_defaults",
        Mock(side_effect=AssertionError("seed defaults")),
    )
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(SystemExit) as result:
        main._run_cli()
    assert result.value.code == 1
    assert "HONEYGAIN" in capsys.readouterr().err
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == original


def test_setup_checks_proxy_policy_before_saving_app_changes(
    config, tmp_path, monkeypatch
):
    from money4band.apps import setup

    m4b, catalog, user = config
    paths = [tmp_path / name for name in ("catalog.json", "m4b.json", "user.json")]
    for path, data in zip(paths, (catalog, m4b, user), strict=True):
        path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for symbol in (
        "collect_user_info",
        "configure_apps",
        "setup_watchtower",
        "save_progress",
        "pause",
    ):
        monkeypatch.setattr(setup, symbol, Mock())
    monkeypatch.setattr(
        "money4band.ui.banner.ensure_nickname", Mock(return_value="Test")
    )
    monkeypatch.setattr("money4band.ui.banner.print_banner", Mock())
    monkeypatch.setattr(setup, "ask_question_yn", Mock(return_value=True))
    monkeypatch.setattr(setup, "validate_proxy_list", Mock())
    monkeypatch.setattr(setup, "write_json", Mock())
    setup.main(*(str(path) for path in paths))
    setup.write_json.assert_not_called()
    setup.validate_proxy_list.assert_not_called()


@pytest.mark.parametrize(
    "overrides",
    [{"removed_sources": ["builtin"]}, {"sources": {"builtin": {"enabled": False}}}],
)
def test_saved_instance_retains_policy_when_builtin_source_hidden(
    config, overrides, tmp_path, monkeypatch
):
    import shutil

    from money4band.core.loader import load_app_config_with_overlays
    from money4band.docker.preflight import ProxyPolicyError
    from money4band.docker.start import check_managed_start

    _, catalog, user = config
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    m4b_path = config_dir / "m4b-config.json"
    user_path = config_dir / "user-config.json"
    user["catalog_overrides"] = overrides
    user_path.write_text(json.dumps(user), encoding="utf-8")
    (tmp_path / "docker-compose.yaml").write_text("services: {}", encoding="utf-8")
    instance = tmp_path / "m4b_proxy_instances" / "proxy-a"
    instance.mkdir(parents=True)
    _saved_proxy_stack(instance / "docker-compose.yaml")
    (instance / "app-config.json").write_text(json.dumps(catalog), encoding="utf-8")
    (instance / "user-config.json").write_text(json.dumps(user), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    effective = load_app_config_with_overlays(str(m4b_path), offline=True)
    assert "HONEYGAIN" not in {e["name"] for e in effective["supported"]["entries"]}
    with pytest.raises(ProxyPolicyError, match=r"proxy-a: HONEYGAIN"):
        check_managed_start(str(m4b_path), str(user_path))


def test_saved_stack_uses_new_frozen_policy_without_overwriting_installed_metadata(
    config, tmp_path, monkeypatch
):
    import shutil
    import sys

    from money4band.docker.preflight import ProxyPolicyError
    from money4band.docker.start import check_managed_start

    _, _, user = config
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    m4b_path = config_dir / "m4b-config.json"
    user_path = config_dir / "user-config.json"
    user["apps"] = {"earnfm": {"enabled": True}}
    user_path.write_text(json.dumps(user), encoding="utf-8")
    entry_path = config_dir / "catalog/supported/EARNFM.json"
    installed = json.loads(entry_path.read_text(encoding="utf-8"))
    installed["app_details"]["ip_policy"]["proxy"] = True  # recorded in 5.1.1
    before = json.dumps(installed)
    entry_path.write_text(before, encoding="utf-8")
    (tmp_path / "docker-compose.yaml").write_text(
        "services:\n  proxy: {image: tunnel}\n  earnfm: {network_mode: 'service:proxy'}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "_MEIPASS", str(ROOT), raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ProxyPolicyError, match=r"main stack: EARNFM"):
        check_managed_start(str(m4b_path), str(user_path))
    assert entry_path.read_text(encoding="utf-8") == before
