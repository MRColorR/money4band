import copy

import pytest

from money4band.apps.setup_plan import SetupEdit, setup_plan
from tests.test_proxy_policy import _entry


def test_setup_plan_masks_all_sources_of_secrets():
    blocked = _entry("BLOCKED", {"proxy": False, "residential": True})
    eligible = _entry("ELIGIBLE", {"proxy": True, "residential": True})
    eligible["flags"] = {"token": {}}
    eligible["user_config_template"] = {"token": "yourEligibleToken"}
    catalog = {"supported": {"active": True, "entries": [blocked, eligible]}}
    saved = {
        "apps": {"blocked": {"enabled": True}, "eligible": {"enabled": True}},
        "proxies": {"enabled": False},
    }
    before = copy.deepcopy(saved)
    edit = SetupEdit(
        mode="proxy",
        exit_ip_type="residential",
        filter="verified",
        proxy_urls=["socks5://dummy:dummy-proxy-value@127.0.0.1:1234"],
        apps={"eligible": {"credentials": {"token": "dummy-app-token"}}},
    )
    plan, preview = setup_plan(saved, catalog, edit)
    assert saved == before
    assert plan["apps"]["eligible"]["token"] == "dummy-app-token"
    assert preview["connection"]["proxy_count"] == 1
    assert preview["excluded"][0]["name"] == "blocked"
    assert [app["visible"] for app in preview["apps"]] == [False, True]
    assert "dummy" not in repr(preview)


def test_unknown_key_or_invalid_url_does_not_echo_input():
    catalog = {"supported": {"active": True, "entries": [_entry("GOOD", {})]}}
    with pytest.raises(ValueError, match="position 1") as err:
        setup_plan({}, catalog, SetupEdit(mode="proxy", proxy_urls=["bad-dummy-value"]))
    assert "dummy" not in str(err.value)


def test_missing_required_credentials_are_reported_for_a_newly_enabled_app():
    from money4band.apps.setup_plan import require_setup_credentials

    app = _entry("NEW", {})
    app["flags"] = {"apikey": {}}
    app["user_config_template"] = {"apikey": "yourNewKey"}
    catalog = {"supported": {"active": True, "entries": [app]}}
    edit = SetupEdit(apps={"new": {"enabled": True}})
    _, preview = setup_plan({}, catalog, edit)
    with pytest.raises(ValueError, match="new.*apikey"):
        require_setup_credentials(edit, preview)


def test_config_view_masks_every_proxy_url():
    from money4band.core.viewer import _mask_dict

    assert _mask_dict(
        {"proxies": {"urls": ["socks5://dummy:dummy@127.0.0.1:1234"]}}
    ) == {"proxies": {"urls": ["****"]}}


@pytest.mark.parametrize("app_filter", [None, "all", "include_restricted"])
def test_setup_filters_provider_rules_and_always_hides_unsupported_routes(app_filter):
    catalog = {
        "supported": {
            "active": True,
            "entries": [
                _entry("RESTRICTED", {"proxy": False}),
                _entry("BROKEN", {"proxy": False}, "bridge"),
                _entry("UNKNOWN", {}),
            ],
        }
    }
    saved = {
        "apps": {
            name: {"enabled": True} for name in ("restricted", "broken", "unknown")
        }
    }
    _, preview = setup_plan(
        saved,
        catalog,
        SetupEdit(
            mode="proxy",
            filter=app_filter,
            proxy_urls=["socks5://127.0.0.1:1234"],
        ),
    )
    include = app_filter == "include_restricted"
    assert [app["name"] for app in preview["apps"] if app["visible"]] == (
        ["restricted", "unknown"] if include else ["unknown"]
    )
    assert {app["name"] for app in preview["excluded"]} == (
        {"broken"} if include else {"restricted", "broken"}
    )
    assert (
        any("Provider restriction" in warning for warning in preview["warnings"])
        == include
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_browser_can_read_and_repair_a_legacy_invalid_proxy(
    monkeypatch, tmp_path, enabled
):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from money4band.api import router_setup

    catalog = {"supported": {"active": True, "entries": [_entry("GOOD", {})]}}
    stored = {
        "resource_limits": {"app_cpu_limit": "fixture"},
        "proxies": {
            "enabled": enabled,
            "urls": ["socks5://127.0.0.1:8123", "invalid-private-proxy"],
        },
    }
    user_config = tmp_path / "user.json"
    user_config.write_text("{}", encoding="utf-8")
    app = FastAPI()
    app.include_router(router_setup.router)
    app.dependency_overrides[router_setup.get_paths] = lambda: SimpleNamespace(
        m4b_config="project.json",
        user_config=str(user_config),
    )
    monkeypatch.setattr(router_setup, "load_json_config", lambda *args: stored)
    monkeypatch.setattr(
        router_setup, "load_app_config_with_overlays", lambda *args, **kw: catalog
    )
    saved = []
    monkeypatch.setattr(router_setup, "create_backup", lambda *args: None)
    monkeypatch.setattr(
        router_setup, "write_json", lambda config, *args, **kw: saved.append(config)
    )
    with TestClient(app) as client:
        loaded = client.get("/api/setup")
        assert loaded.status_code == 200
        assert loaded.json()["connection"]["invalid_proxy_count"] == 1
        assert loaded.json()["connection"]["proxy_count"] == 1
        assert "invalid-private-proxy" not in loaded.text
        direct = client.post("/api/setup/preview", json={"mode": "direct"})
        assert direct.status_code == 200
        active = client.post("/api/setup/preview", json={"mode": "proxy"})
        assert active.status_code == 422
        assert "invalid-private-proxy" not in active.text
        if enabled:
            partial_save = client.post(
                "/api/setup/save", json={"device_name": "repair"}
            )
            assert partial_save.status_code == 422 and not saved
            assert "invalid-private-proxy" not in partial_save.text
        replacement = client.post(
            "/api/setup/preview",
            json={
                "mode": "proxy",
                "proxy_urls": ["socks5://127.0.0.1:8124"],
            },
        )
        assert replacement.status_code == 200
        assert replacement.json()["connection"]["invalid_proxy_count"] == 0
        direct_save = client.post("/api/setup/save", json={"mode": "direct"})
        assert direct_save.status_code == 200
        assert saved[-1]["proxies"]["urls"] == stored["proxies"]["urls"]
        assert "invalid-private-proxy" not in direct_save.text


def test_setup_exposes_generated_uuid_and_manual_enrollment_without_values():
    from money4band.apps.setup_plan import require_setup_credentials

    app = _entry("NEW", {})
    app["dashboard"] = "https://provider.example.invalid/dashboard"
    app["flags"] = {
        "apikey": {},
        "uuid": {"length": 64, "claimURLBase": "Use your UUID"},
        "manual": {"instructions": "Claim your node in the provider dashboard."},
    }
    catalog = {"supported": {"active": True, "entries": [app]}}
    edit = SetupEdit(
        apps={"new": {"enabled": True, "credentials": {"apikey": "synthetic-private"}}}
    )
    config, preview = setup_plan({}, catalog, edit)
    row = preview["apps"][0]
    fields = {field["key"]: field for field in row["fields"]}
    assert fields["apikey"]["required"]
    assert fields["uuid"]["generated"] and not fields["uuid"]["required"]
    assert row["provider_url"] == app["dashboard"]
    assert row["manual_instructions"][0] == app["flags"]["manual"]["instructions"]
    assert "synthetic-private" not in repr(preview)
    assert config["apps"]["new"]["uuid"] not in repr(preview)
    require_setup_credentials(edit, preview)
