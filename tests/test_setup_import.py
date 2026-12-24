import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from money4band.apps.setup_import import SetupImportError, plan_setup_import
from money4band.core.catalog_store import aggregate
from money4band.core.loader import load_json_config


@pytest.fixture(scope="module")
def catalog():
    path = "config/m4b-config.json"
    return aggregate(load_json_config(path), path)


def test_cashfactory_maps_configured_apps_without_showing_values(catalog):
    source = """
    DEVICE_NAME=example-node
    HONEYGAIN_EMAIL=demo@example.invalid
    HONEYGAIN_PASSWD='literal $pass # sample'
    RP_API_KEY='local-test-key'
    RP_EMAIL=unused@example.invalid
    IPROYALPAWNS_EMAIL=<email>
    IPROYALPAWNS_PASSWD=<password>
    PROXYRACK_HOST_UUID=FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF
    _COMPOSE_PROJECT_NAME=cashfactory
    """
    plan = plan_setup_import("cashfactory", source, {"apps": {}}, catalog)

    assert plan.config["device_info"]["device_name"] == "example-node"
    assert plan.config["apps"]["honeygain"]["password"] == "literal $pass # sample"
    assert plan.config["apps"]["honeygain"]["enabled"]
    assert not plan.config["apps"]["repocket"]["enabled"]
    assert plan.config["apps"]["repocket"]["apikey"] != "local-test-key"
    assert any("repocket is unavailable" in note for note in plan.preview()["skipped"])
    assert plan.config["apps"]["proxyrack"]["uuid"] == "F" * 64
    assert not plan.config["apps"]["proxyrack"]["enabled"]
    assert not plan.config["apps"]["iproyalpawns"]["enabled"]
    assert any(
        "ProxyRack".casefold() in note.casefold() for note in plan.preview()["skipped"]
    )
    for secret in ("demo@example.invalid", "literal $pass", "local-test-key", "F" * 64):
        assert secret not in json.dumps(plan.preview())
        assert secret not in repr(plan)


def test_internetincome_preserves_existing_choices_and_flags_manual_steps(catalog):
    source = """
    DEVICE_NAME='source-device'
    REPOCKET_API='new-test-key'
    HONEYGAIN_EMAIL='other@example.invalid'
    HONEYGAIN_PASSWORD='password'
    PROXYBASE_ACCOUNT_ID='ambiguous-old-id'
    PROXYRACK_API='test-api-key'
    UR_AUTH_TOKEN='test-auth-code'
    AUTO_UPDATE_CONTAINERS=false
    USE_PROXIES=false
    """
    saved = {
        "settings": {"setup_completed": True},
        "device_info": {"device_name": "saved-device"},
        "proxies": {"enabled": True, "url": "socks5://proxy.example.invalid:1080"},
        "apps": {"repocket": {"apikey": "saved-api-key", "enabled": False}},
    }
    plan = plan_setup_import("internetincome", source, saved, catalog)

    assert plan.config["device_info"] == saved["device_info"]
    assert plan.config["proxies"] == saved["proxies"]
    assert plan.config["apps"]["repocket"] == saved["apps"]["repocket"]
    assert plan.config["apps"]["proxyrack"]["apikey"] == "test-api-key"
    assert not plan.config["apps"]["proxyrack"]["enabled"]
    assert not plan.config["apps"]["urnetwork"]["enabled"]
    assert not plan.config["apps"]["proxybase"]["enabled"]
    assert "honeygain" not in saved["apps"]


def test_cashfactory_import_honors_archive_opt_in(catalog):
    enabled_catalog = {
        **catalog,
        "deprecated": {**catalog["deprecated"], "active": True},
    }
    plan = plan_setup_import(
        "cashfactory", "RP_API_KEY='local-test-key'", {}, enabled_catalog
    )
    assert plan.config["apps"]["repocket"] == {
        "enabled": True,
        "apikey": "local-test-key",
    }


def test_another_account_does_not_fill_a_missing_saved_password(catalog):
    saved = {"apps": {"honeygain": {"enabled": False, "email": "old@example.invalid"}}}
    source = "HONEYGAIN_EMAIL=new@example.invalid\nHONEYGAIN_PASSWORD='password'"

    plan = plan_setup_import("internetincome", source, saved, catalog)

    assert not plan.config["apps"]["honeygain"]["enabled"]
    assert plan.config["apps"]["honeygain"]["password"] != "password"
    assert any("matching account" in note for note in plan.preview()["skipped"])


def test_repeating_the_same_import_does_not_rewrite_settings(catalog):
    source = "ANTGAIN_API_KEY=portable-key\nAUTO_UPDATE_CONTAINERS=false"
    first = plan_setup_import("internetincome", source, {}, catalog)
    again = plan_setup_import("internetincome", source, first.config, catalog)

    assert again.config == first.config
    assert again.preview()["changes"] == []


def test_legacy_preserves_compatible_identity_and_rejects_changed_credential(catalog):
    old = {
        "user": {"Nickname": "Local", "email": "demo@example.invalid"},
        "device_info": {"device_name": "old-device", "os_type": "old-host"},
        "apps": {
            "proxyrack": {"enabled": True, "apikey": "test-key", "uuid": "a" * 64},
            "proxybase": {"enabled": True, "userid": "old-userid"},
            "mystnode": {"enabled": True, "ports": [4555]},
        },
        "proxies": {
            "enabled": True,
            "url": "socks5://user:test@proxy.example.invalid:1080",
        },
        "watchtower": {"enabled": False},
        "m4b_dashboard": {"enabled": True, "ports": [8888]},
        "compose_config_common": {"service": {"image": "outside-managed-catalog"}},
    }
    plan = plan_setup_import("m4b-4.11", json.dumps(old), {}, catalog)
    assert plan.config["apps"]["proxyrack"]["uuid"] == "a" * 64
    assert plan.config["apps"]["proxyrack"]["enabled"]
    assert plan.config["apps"]["mystnode"]["ports"] == [4555]
    assert not plan.config["apps"]["proxybase"]["enabled"]
    assert plan.config["proxies"]["url"] == old["proxies"]["url"]
    assert plan.config["m4b_dashboard"]["port"] == 8888
    assert plan.config["watchtower"]["enabled"] is False
    assert "os_type" not in plan.config["device_info"]
    assert "compose_config_common" not in plan.config
    assert "old-userid" not in repr(plan.preview())


@pytest.mark.parametrize(
    "value", ("$(echo unsafe)", "${SECRET}", "`echo unsafe`", "'unfinished")
)
def test_shell_or_compose_expression_requires_reentry_without_echo(value, catalog):
    source = f"REPOCKET_API={value}\nANTGAIN_API_KEY=portable-key"
    plan = plan_setup_import("internetincome", source, {}, catalog)
    assert not plan.config["apps"]["repocket"]["enabled"]
    assert plan.config["apps"]["antgain"]["enabled"]
    assert any("REPOCKET_API" in note for note in plan.preview()["skipped"])
    assert value not in repr(plan.preview())


@pytest.mark.parametrize(
    ("source", "content"),
    (
        ("internetincome", "HONEYGAIN_EMAIL=a@example.invalid\nUSE_PROXIES=true"),
        ("cashfactory", "NOT_A_CASHFACTORY_KEY=unrecognized-value"),
        (
            "cashfactory",
            "REPOCKET_API=unrecognized-value\nTRAFFMONETIZER_TOKEN=portable",
        ),
        (
            "internetincome",
            "RP_API_KEY=unrecognized-value\nTRAFFMONETIZER_TOKEN=portable",
        ),
        (
            "cashfactory",
            "HONEYGAIN_EMAIL=a@example.invalid\nHONEYGAIN_EMAIL=b@example.invalid",
        ),
        ("m4b-4.11", '{"apps":[],"probe":"unrecognized-value"}'),
        ("m4b-4.11", '{"apps":{},"apps":{},"device_info":{}}'),
        ("m4b-4.11", "M4B_ENCRYPTED:unrecognized-value"),
        ("unknown", "private-value"),
    ),
)
def test_unsupported_ambiguous_or_incomplete_routes_are_rejected_safely(
    source, content, catalog
):
    with pytest.raises(SetupImportError) as error:
        plan_setup_import(source, content, {}, catalog)
    assert "unrecognized-value" not in str(error.value)
    assert "private-value" not in str(error.value)
    assert "@example.invalid" not in str(error.value)


@pytest.fixture
def import_client(catalog, tmp_path, monkeypatch):
    from money4band.api._deps import ConfigPaths, get_paths
    from money4band.api.router_import import router

    monkeypatch.setenv("M4B_DATA_DIR", str(tmp_path / "isolated-runtime"))
    path = tmp_path / "user-config.json"
    path.write_text(
        '{"apps": {}, "settings": {"setup_completed": true}}', encoding="utf-8"
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_paths] = lambda: ConfigPaths(
        user_config=str(path), app_config="test-catalog"
    )
    monkeypatch.setattr(
        "money4band.apps.setup_import.load_app_config_with_overlays",
        lambda *args, **kwargs: catalog,
    )
    return TestClient(app), path


def test_import_api_previews_then_backs_up_and_saves_encrypted(import_client, tmp_path):
    from money4band.core.crypto import is_file_encrypted

    client, path = import_client
    original = path.read_bytes()
    payload = {
        "source": "cashfactory",
        "content": "TRAFFMONETIZER_TOKEN='local-test-secret'",
    }

    formats = client.get("/api/import/formats")
    preview = client.post("/api/import/preview", json=payload)

    assert set(formats.json()["formats"]) == {
        "m4b-4.11",
        "cashfactory",
        "internetincome",
    }
    assert preview.status_code == 200 and "local-test-secret" not in preview.text
    assert path.read_bytes() == original
    assert not (tmp_path / "isolated-runtime").exists()

    saved = client.post("/api/import/save", json=payload)
    assert saved.status_code == 200 and "local-test-secret" not in saved.text
    assert is_file_encrypted(str(path))
    assert (
        load_json_config(str(path))["apps"]["traffmonetizer"]["token"]
        == "local-test-secret"
    )
    backups = list((tmp_path / "isolated-runtime").glob("backups/user-config.*.bak"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    ciphertext = path.read_bytes()

    repeat = client.post("/api/import/save", json=payload)
    assert repeat.status_code == 422
    assert path.read_bytes() == ciphertext


def test_import_api_invalid_body_and_blocked_proxy_do_not_write(import_client):
    client, path = import_client
    original = path.read_bytes()
    malformed = client.post(
        "/api/import/preview", json={"source": [], "content": "local-test-secret"}
    )
    assert malformed.status_code == 422 and "local-test-secret" not in malformed.text

    path.write_text(
        '{"apps": {}, "proxies": {"enabled": true, "url": "socks5://example.invalid:1080"}}',
        encoding="utf-8",
    )
    proxy_config = path.read_bytes()
    source = "HONEYGAIN_EMAIL=demo@example.invalid\nHONEYGAIN_PASSWD=local-test-secret"
    blocked = client.post(
        "/api/import/save", json={"source": "cashfactory", "content": source}
    )

    assert blocked.status_code == 409 and "honeygain" in blocked.json()["detail"]
    assert "local-test-secret" not in blocked.text
    assert path.read_bytes() == proxy_config != original
