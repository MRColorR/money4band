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
