import json
from pathlib import Path

import pytest

from money4band.api import _deps
from money4band.api.router_stack import _start_args
from money4band.core.catalog_store import default_envelope


@pytest.fixture
def catalog_files(tmp_path, monkeypatch):
    paths = _deps.ConfigPaths(
        config_dir=str(tmp_path),
        base_dir=str(tmp_path),
        m4b_config=str(tmp_path / "m4b-config.json"),
        app_config=str(tmp_path / "m4b-config.json"),
        user_config=str(tmp_path / "user-config.json"),
    )
    monkeypatch.setattr(_deps, "_paths", paths)
    monkeypatch.setattr(_deps, "_cache", _deps._ConfigCache())
    Path(paths.m4b_config).write_text(json.dumps({"catalog": default_envelope()}))
    bundle = tmp_path / "catalog" / "supported" / "EXAMPLE.json"
    bundle.parent.mkdir(parents=True)
    bundle.write_text(json.dumps({"name": "EXAMPLE", "profile": "residential"}))
    return paths, bundle


@pytest.mark.parametrize("filename", ["user-config.json", "custom-user.json"])
def test_catalog_and_stack_profiles_follow_configured_overrides(
    catalog_files, filename
):
    paths, _ = catalog_files
    paths.user_config = str(Path(paths.config_dir) / filename)
    user_path = Path(paths.user_config)
    user_config = {
        "apps": {"example": {"enabled": True}},
        "watchtower": {"enabled": False},
    }
    user_path.write_text(json.dumps(user_config))
    assert _deps.load_app_config()["supported"]["active"] is True
    assert _start_args(paths)["profiles"] == ("residential",)

    user_config["catalog_overrides"] = {"categories": {"supported": {"active": False}}}
    user_path.write_text(json.dumps(user_config))
    assert _deps.load_app_config()["supported"]["active"] is False
    assert _start_args(paths)["profiles"] == ()


def test_stack_profiles_follow_refreshed_bundles(catalog_files):
    paths, bundle = catalog_files
    Path(paths.user_config).write_text(
        json.dumps(
            {"apps": {"example": {"enabled": True}}, "watchtower": {"enabled": False}}
        )
    )
    assert _start_args(paths)["profiles"] == ("residential",)

    bundle.write_text(json.dumps({"name": "EXAMPLE", "profile": "datacenter"}))
    assert _start_args(paths)["profiles"] == ("datacenter",)
