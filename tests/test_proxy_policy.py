import json
from copy import deepcopy
from unittest.mock import patch

import pytest
import yaml

from money4band.docker.compose_builder import assemble_docker_compose
from money4band.network.proxy_policy import (
    ProxyPolicyError,
    assess_proxy_app,
    proxy_plan,
)
from tests.test_compose_builder import _make_configs


def _entry(name, rules, network="service:proxy"):
    entry = {
        "name": name,
        "compose_config": {"image": "example/app:latest"},
        "app_details": {"ip_policy": rules},
    }
    if network:
        entry["compose_config_proxy"] = {"network_mode": network}
    return entry


@pytest.mark.parametrize(
    ("rules", "exit_type", "network", "status"),
    [
        (
            {"proxy": False, "residential": True},
            "residential",
            "service:proxy",
            "blocked",
        ),
        (
            {"proxy": True, "datacenter": False},
            "datacenter",
            "service:proxy",
            "blocked",
        ),
        (
            {"proxy": True, "residential": True},
            "residential",
            "service:proxy",
            "verified",
        ),
        ({"proxy": True}, "residential", "service:proxy", "unverified"),
        ({}, "mixed", "service:proxy", "unverified"),
        ({"proxy": True}, "mixed", "", "blocked"),
        ({"proxy": True}, "mixed", "service:unrelated", "blocked"),
    ],
)
def test_proxy_permission_is_distinct_from_exit_ip_and_network(
    rules, exit_type, network, status
):
    rule = assess_proxy_app(_entry("APP", rules, network), exit_type)
    assert rule.status == status
    assert rule.reason


def test_direct_config_keeps_all_selected_apps():
    app = _entry("DIRECT", {"proxy": False}, "")
    catalog = {"supported": {"active": True, "entries": [app]}}
    assert proxy_plan(catalog, {"apps": {"direct": {"enabled": True}}}) == {}


def test_generate_skips_blocked_never_disables_saved_selection(tmp_path, capsys):
    m4b, catalog, user = _make_configs(tmp_path)
    catalog["supported"]["entries"] = [
        _entry("BLOCKED", {"proxy": False}),
        _entry("OLDER", {}),
    ]
    user["apps"] = {"blocked": {"enabled": True}, "older": {"enabled": True}}
    user["proxies"]["enabled"] = True
    before = deepcopy(user)
    path = tmp_path / "docker-compose.yaml"
    with patch(
        "money4band.docker.compose_builder.check_img_arch_support", return_value=True
    ):
        assemble_docker_compose(m4b, catalog, user, str(path))

    services = yaml.safe_load(path.read_text())["services"]
    assert "blocked" not in services
    assert services["older"]["network_mode"] == "service:proxy"
    assert user == before
    output = capsys.readouterr().out
    assert "blocked" in output and "disabled" in output
    assert "older" in output and "unverified" in output


def test_refuse_empty_proxy_stack_before_overwriting_compose(tmp_path):
    m4b, catalog, user = _make_configs(tmp_path)
    catalog["supported"]["entries"] = [_entry("EARNAPP", {"proxy": False})]
    user["proxies"]["enabled"] = True
    path = tmp_path / "docker-compose.yaml"
    path.write_text("previous")
    with pytest.raises(ProxyPolicyError, match="earnapp"):
        assemble_docker_compose(m4b, catalog, user, str(path))
    assert path.read_text() == "previous"


def test_saved_proxy_stack_rejects_restricted_app_even_if_now_disabled(tmp_path):
    from money4band.network.proxy_policy import check_proxy_compose

    path = tmp_path / "docker-compose.yaml"
    path.write_text(
        "services:\n  proxy: {}\n  restricted:\n    network_mode: service:proxy\n"
    )
    catalog = {
        "supported": {
            "active": True,
            "entries": [_entry("RESTRICTED", {"proxy": False})],
        }
    }
    with pytest.raises(ProxyPolicyError, match="restricted"):
        check_proxy_compose(path, catalog, {"apps": {"restricted": {"enabled": False}}})


def test_proxy_selected_with_stale_direct_compose_fails_without_fallback(tmp_path):
    from money4band.network.proxy_policy import check_proxy_compose

    path = tmp_path / "docker-compose.yaml"
    path.write_text("services:\n  earning: {}\n")
    catalog = {"supported": {"active": True, "entries": [_entry("EARNING", {})]}}
    with pytest.raises(ProxyPolicyError, match="earning"):
        check_proxy_compose(path, catalog, {"proxies": {"enabled": True}})


def test_saved_proxy_stack_cannot_run_after_direct_is_selected(tmp_path):
    from money4band.network.proxy_policy import check_proxy_compose

    path = tmp_path / "docker-compose.yaml"
    path.write_text(
        "services:\n  proxy: {}\n  paid:\n    network_mode: service:proxy\n"
    )
    catalog = {"supported": {"active": True, "entries": [_entry("PAID", {})]}}
    with pytest.raises(ProxyPolicyError, match="Direct"):
        check_proxy_compose(path, catalog, {"proxies": {"enabled": False}})


def test_service_missing_from_current_catalog_cannot_bypass_proxy(tmp_path):
    from money4band.network.proxy_policy import check_proxy_compose

    path = tmp_path / "docker-compose.yaml"
    path.write_text(
        "services:\n  proxy: {}\n  old-service:\n    network_mode: bridge\n"
    )
    with pytest.raises(ProxyPolicyError, match="old-service"):
        check_proxy_compose(path, {}, {"proxies": {"enabled": True}})


def test_verified_proxy_filter_does_not_run_hidden_saved_apps():
    older = _entry("OLDER", {})
    allowed = _entry("ALLOWED", {"proxy": True, "residential": True})
    catalog = {"supported": {"active": True, "entries": [older, allowed]}}
    plan = proxy_plan(
        catalog,
        {
            "apps": {"older": {"enabled": True}, "allowed": {"enabled": True}},
            "proxies": {
                "enabled": True,
                "exit_ip_type": "residential",
                "app_filter": "verified",
            },
        },
    )
    assert plan["allowed"].status == "verified"
    assert plan["older"].status == "blocked"


def test_start_rejects_missing_configured_instance_before_calling_docker(
    tmp_path, monkeypatch, capsys
):
    from subprocess import CompletedProcess
    from unittest.mock import Mock

    from money4band.docker.start import start_all_stacks

    command = Mock(return_value=CompletedProcess([], 0, stdout="", stderr=""))
    monkeypatch.setattr("money4band.docker.start.subprocess.run", command)
    monkeypatch.setattr("money4band.docker.start.start_stack", Mock(return_value=True))
    assert not start_all_stacks(
        instances_dir=str(tmp_path / "instances"),
        instance_projects=["configured-but-missing"],
        skip_questions=True,
    )
    command.assert_not_called()
    assert "configured-but-missing" in capsys.readouterr().out


def test_money4band_route_block_is_distinct_from_provider_permission():
    source = "https://provider.example.invalid/terms"
    app = _entry(
        "PROBE",
        {
            "proxy": "undocumented",
            "proxy_supported": False,
            "proxy_source": source,
            "proxy_notes": "Money4Band keeps this tunnel route disabled.",
        },
    )
    decision = assess_proxy_app(app, "residential")

    assert decision.status == "blocked"
    assert decision.reason == "Money4Band keeps this tunnel route disabled."
    assert decision.source == source


def test_unverified_policy_shows_provider_source_without_allowing_verified_mode():
    source = "https://provider.example.invalid/terms"
    app = _entry(
        "PROBE",
        {
            "proxy": "undocumented",
            "residential": True,
            "proxy_notes": "The provider documents direct home connections.",
            "proxy_source": source,
        },
    )
    decision = assess_proxy_app(app, "residential")

    assert decision.status == "unverified"
    assert decision.reason == "The provider documents direct home connections."
    assert decision.source == source


@pytest.mark.parametrize("first_rule", [{"proxy": False}, {"datacenter": False}])
def test_explicit_proxy_override_preserves_tunnel_guard_in_compose_and_start(
    tmp_path, first_rule
):
    from money4band.network.proxy_policy import check_proxy_compose

    m4b, catalog, user = _make_configs(tmp_path)
    catalog["supported"]["entries"] = [
        _entry("RESTRICTED", first_rule),
        _entry("BAD_ROUTE", {"proxy": False}, "bridge"),
        _entry("DISABLED_ROUTE", {"proxy": False, "proxy_supported": False}),
    ]
    user["apps"] = {
        name: {"enabled": True}
        for name in ("restricted", "bad_route", "disabled_route")
    }
    user["proxies"].update(
        enabled=True, app_filter="include_restricted", exit_ip_type="datacenter"
    )
    path = tmp_path / "docker-compose.yaml"
    with patch(
        "money4band.docker.compose_builder.check_img_arch_support", return_value=True
    ):
        assemble_docker_compose(m4b, catalog, user, str(path))
    services = yaml.safe_load(path.read_text())["services"]
    assert services["restricted"]["network_mode"] == "service:proxy"
    assert {"bad_route", "disabled_route"}.isdisjoint(services)
    check_proxy_compose(path, catalog, user)
    user["proxies"]["app_filter"] = "all"
    with pytest.raises(ProxyPolicyError, match="restricted"):
        check_proxy_compose(path, catalog, user)


@pytest.mark.parametrize("archive_active", [False, True])
def test_archived_app_follows_category_and_preserves_settings(
    tmp_path, capsys, archive_active
):
    m4b, catalog, user = _make_configs(tmp_path)
    archived = _entry("ARCHIVED", {"proxy_supported": False})
    archived["app_details"]["status"] = "retired"
    catalog["supported"]["entries"] = [_entry("WORKING", {})]
    catalog["deprecated"] = {"active": archive_active, "entries": [archived]}
    user["apps"] = {
        "archived": {"enabled": True, "token": "synthetic"},
        "working": {"enabled": True},
    }
    before = deepcopy(user)
    path = tmp_path / "docker-compose.yaml"
    with patch(
        "money4band.docker.compose_builder.check_img_arch_support", return_value=True
    ):
        assemble_docker_compose(m4b, catalog, user, str(path))

    assert (
        "archived" in yaml.safe_load(path.read_text())["services"]
    ) is archive_active
    assert (
        "archived apps are disabled" in capsys.readouterr().out
    ) is not archive_active
    assert user == before


@pytest.mark.parametrize("proxy", [True, False])
def test_archived_provider_cannot_start_from_old_compose(tmp_path, proxy):
    from money4band.network.proxy_policy import check_proxy_compose

    archived = _entry("ARCHIVED", {"proxy_supported": False})
    archived["app_details"]["status"] = "retired"
    catalog = {"deprecated": {"active": False, "entries": [archived]}}
    path = tmp_path / "docker-compose.yaml"
    path.write_text(
        "services:\n  proxy: {}\n  archived:\n    network_mode: service:proxy\n"
        if proxy
        else "services:\n  archived: {}\n"
    )
    with pytest.raises(ProxyPolicyError, match="archived"):
        check_proxy_compose(
            path,
            catalog,
            {"proxies": {"enabled": proxy, "app_filter": "include_restricted"}},
        )


@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.parametrize("service", ["iproyalpawns", "repocket"])
@pytest.mark.parametrize("archive_active", [False, True])
def test_saved_archived_provider_follows_category_without_builtin_source(
    tmp_path, replacement, service, archive_active
):
    from money4band.network.proxy_policy import check_proxy_compose

    path = tmp_path / "docker-compose.yaml"
    path.write_text(f"services:\n  {service}: {{}}\n")
    catalog = {
        "newcomers": {
            "active": True,
            "entries": [_entry(service.upper(), {})] if replacement else [],
        },
        "deprecated": {"active": archive_active, "entries": []},
    }
    config = {"proxies": {"enabled": False}}
    if archive_active:
        check_proxy_compose(path, catalog, config)
    else:
        with pytest.raises(
            ProxyPolicyError, match=f"Archived apps are disabled.*{service}"
        ):
            check_proxy_compose(path, catalog, config)


@pytest.mark.parametrize("active", [False, True])
def test_saved_builtin_hard_proxy_block_survives_catalog_changes(tmp_path, active):
    from money4band.network.proxy_policy import check_proxy_compose

    path = tmp_path / "docker-compose.yaml"
    path.write_text(
        "services:\n  proxy: {}\n  packetstream:\n    network_mode: service:proxy\n"
    )
    catalog = {
        "newcomers": {
            "active": active,
            "entries": [_entry("PACKETSTREAM", {"proxy": True})],
        }
    }
    with pytest.raises(ProxyPolicyError, match="packetstream.*disabled"):
        check_proxy_compose(
            path,
            catalog,
            {"proxies": {"enabled": True, "app_filter": "include_restricted"}},
        )


@pytest.mark.parametrize("category", ["supported", "deprecated"])
def test_saved_proxy_stack_only_allows_retired_app_after_archive_opt_in(
    tmp_path, category
):
    from money4band.network.proxy_policy import check_proxy_compose

    entry = _entry("LEGACY", {"proxy": True, "residential": True})
    entry["app_details"]["status"] = "retired"
    catalog = {
        "deprecated": {"active": True, "entries": []},
        category: {"active": True, "entries": [entry]},
    }
    path = tmp_path / "docker-compose.yaml"
    path.write_text(
        "services:\n  proxy: {}\n  legacy:\n    network_mode: service:proxy\n"
    )
    config = {"proxies": {"enabled": True, "exit_ip_type": "residential"}}
    if category == "deprecated":
        check_proxy_compose(path, catalog, config)
    else:
        with pytest.raises(ProxyPolicyError, match="legacy: this app was retired"):
            check_proxy_compose(path, catalog, config)


def test_saved_hidden_builtin_keeps_explicit_provider_override(tmp_path):
    from money4band.network.proxy_policy import check_proxy_compose

    path = tmp_path / "docker-compose.yaml"
    path.write_text(
        "services:\n  proxy: {}\n  honeygain:\n    network_mode: service:proxy\n"
        "  custom:\n    network_mode: service:proxy\n"
        "  older:\n    network_mode: service:proxy\n"
    )
    catalog = {
        "newcomers": {"active": True, "entries": [_entry("CUSTOM", {})]},
    }
    with pytest.raises(ProxyPolicyError, match="honeygain"):
        check_proxy_compose(path, catalog, {"proxies": {"enabled": True}})
    check_proxy_compose(
        path,
        catalog,
        {"proxies": {"enabled": True, "app_filter": "include_restricted"}},
    )


def test_saved_child_bundle_uses_shipped_policy_when_source_is_disabled(tmp_path):
    from money4band.core.catalog_store import default_envelope
    from money4band.docker.start import check_saved_proxy_stacks

    app_config = tmp_path / "m4b-config.json"
    app_config.write_text(json.dumps({"catalog": default_envelope()}))
    user_config = tmp_path / "user-config.json"
    user_config.write_text(
        json.dumps(
            {
                "catalog_overrides": {"sources": {"builtin": {"enabled": False}}},
                "proxies": {"enabled": True, "instance_projects": ["legacy-project"]},
            }
        )
    )
    instance_dir = tmp_path / "m4b_proxy_instances" / "legacy-project"
    instance_dir.mkdir(parents=True)
    (instance_dir / "user-config.json").write_text(
        json.dumps({"proxies": {"enabled": True, "app_filter": "include_restricted"}})
    )
    (instance_dir / "docker-compose.yaml").write_text(
        "services:\n  proxy: {}\n  mystnode:\n    network_mode: service:proxy\n"
    )

    with pytest.raises(ProxyPolicyError, match="mystnode.*disabled"):
        check_saved_proxy_stacks(
            str(app_config), str(user_config), base_dir=str(tmp_path)
        )
