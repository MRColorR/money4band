"""Portable archive routes and their dashboard trust boundary."""

from __future__ import annotations

import json
import os
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from money4band.api import server
from money4band.api._deps import ConfigPaths, get_paths
from money4band.core import portable
from money4band.core.crypto import MAGIC_PREFIX

_ROUTE = "/api/backups/portable"
_AUTH = {"Authorization": "Bearer fixture-key"}
_ZIP = b"PK fixture payload"


@pytest.fixture
def paths(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    result = ConfigPaths(
        config_dir=str(config),
        m4b_config=str(config / "m4b-config.json"),
        user_config=str(config / "user-config.json"),
        base_dir=str(tmp_path),
    )
    monkeypatch.setitem(server.app.dependency_overrides, get_paths, lambda: result)
    monkeypatch.setattr(server, "_api_key", "fixture-key")
    monkeypatch.setattr(server, "_exposed", False)
    return result


@pytest.fixture
def client(paths):
    return TestClient(server.app, base_url="http://localhost", client=("127.0.0.1", 1))


def _mock_manager(monkeypatch, fn=None):
    manager = Mock(side_effect=fn)
    monkeypatch.setattr(portable, "run_portable_operation", manager, raising=False)
    return manager


@pytest.mark.parametrize("header", ["Forwarded", "X-Forwarded-For"])
def test_update_from_forwarding_proxy_is_rejected(client, monkeypatch, header):
    updater = Mock(return_value=True)
    monkeypatch.setattr("money4band.updater.apply_update", updater)
    monkeypatch.setattr(
        "money4band.api.router_update.load_m4b_config", lambda: {"project": {}}
    )

    response = client.post(
        "/api/update/apply",
        headers={header: "127.0.0.1"},
        json={"version": "5.1.2"},
    )

    assert response.status_code == 403
    updater.assert_not_called()


def test_create_list_and_download(client, paths, monkeypatch):
    def create(base, project, user, archive, *, operation, dashboard_pid):
        assert base == Path(paths.base_dir)
        assert project == Path(paths.m4b_config)
        assert user == Path(paths.user_config)
        assert operation == "backup"
        assert dashboard_pid is None
        assert client.get(_ROUTE).json() == {"archives": []}
        archive.write_bytes(_ZIP)

    manager = _mock_manager(monkeypatch, create)
    assert client.get(_ROUTE).json() == {"archives": []}
    response = client.post(_ROUTE, json={})
    assert response.status_code == 200
    metadata = response.json()
    assert metadata == {"name": metadata["name"], "size": len(_ZIP)}
    assert manager.call_count == 1
    assert client.get(_ROUTE).json() == {"archives": [metadata]}
    response = client.get(f"{_ROUTE}/{metadata['name']}")
    assert response.status_code == 200
    assert response.content == _ZIP
    assert response.headers["content-type"] == "application/zip"
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="{metadata["name"]}"'
    )
    assert response.headers["cache-control"] == "no-store"
    assert (Path(paths.base_dir) / ".backup" / "portable" / metadata["name"]).is_file()


def test_restore_stream_is_private_and_cleaned(client, paths, monkeypatch):
    restored_from = []

    def restore(base, project, user, archive, *, operation, dashboard_pid):
        assert base == Path(paths.base_dir)
        assert project == Path(paths.m4b_config)
        assert user == Path(paths.user_config)
        assert operation == "restore"
        assert dashboard_pid == os.getpid()
        assert archive.read_bytes() == _ZIP
        restored_from.append(archive)

    _mock_manager(monkeypatch, restore)
    response = client.post(
        f"{_ROUTE}/restore",
        headers={
            "Content-Type": "application/zip",
            "Content-Disposition": 'attachment; filename="client.zip"',
        },
        content=iter((_ZIP[:2], _ZIP[2:])),
    )
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert restored_from[0].name != "client.zip"
    assert not restored_from[0].exists()


@pytest.mark.parametrize(
    ("media_type", "body", "status"),
    [
        ("text/plain", _ZIP, 415),
        ("application/zip", b"", 400),
    ],
)
def test_restore_rejects_empty_or_wrong_media_type(
    client, monkeypatch, media_type, body, status
):
    manager = _mock_manager(monkeypatch)
    response = client.post(
        f"{_ROUTE}/restore", headers={"Content-Type": media_type}, content=body
    )
    assert response.status_code == status
    manager.assert_not_called()


def test_active_stack_and_private_errors_are_sanitized(client, monkeypatch):
    secret = "PRIVATE-PROVIDER-SECRET-AND-PATH"
    _mock_manager(
        monkeypatch, ValueError(f"Stop the M4B stack before continuing. {secret}")
    )
    response = client.post(_ROUTE)
    assert response.status_code == 409
    assert "Stop the M4B stack" in response.json()["detail"]
    assert secret not in response.text

    _mock_manager(monkeypatch, ValueError(secret))
    response = client.post(
        f"{_ROUTE}/restore",
        headers={"Content-Type": "application/zip"},
        content=_ZIP,
    )
    assert response.status_code == 400
    assert secret not in response.text
    assert client.get(_ROUTE).json() == {"archives": []}


def test_archive_access_requires_direct_loopback_and_existing_auth(paths, monkeypatch):
    monkeypatch.setattr(server, "_exposed", True)
    monkeypatch.setattr(server, "_scoped_containers", AsyncMock(side_effect=OSError))
    lan = TestClient(server.app, base_url="http://localhost", client=("192.0.2.5", 1))
    local = TestClient(server.app, base_url="http://localhost", client=("::1", 1))
    assert lan.get(_ROUTE).status_code == 401
    assert lan.get(_ROUTE, headers=_AUTH).status_code == 403
    assert local.get(_ROUTE).status_code == 401
    assert local.get(_ROUTE, headers=_AUTH).status_code == 200
    for browser, headers, allowed in (
        (lan, _AUTH, False),
        (local, _AUTH, True),
        (local, {**_AUTH, "X-Forwarded-For": "127.0.0.1"}, False),
    ):
        response = browser.get("/api/status", headers=headers)
        assert response.status_code == 200
        assert response.json()["dashboard_access"] == "network"
        assert response.json()["capabilities"]["portable_backups"] is allowed
    assert (
        local.get(_ROUTE, headers={**_AUTH, "X-Forwarded-For": "127.0.0.1"}).status_code
        == 403
    )
    assert (
        local.post(
            _ROUTE, headers={**_AUTH, "Origin": "https://other.invalid"}
        ).status_code
        == 403
    )


def test_archive_download_does_not_follow_links(client, paths):
    base = Path(paths.base_dir)
    directory = base / ".backup" / "portable"
    directory.mkdir(parents=True, mode=0o700)
    target = base / "outside.zip"
    target.write_bytes(_ZIP)
    name = "m4b-portable-20261218T001200Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.zip"
    try:
        (directory / name).symlink_to(target)
    except OSError:
        pytest.skip("This test environment does not permit symlinks")
    assert client.get(_ROUTE).json() == {"archives": []}
    assert client.get(f"{_ROUTE}/{name}").status_code == 404


def test_archive_download_does_not_accept_other_filenames(client, paths):
    directory = Path(paths.base_dir) / ".backup" / "portable"
    directory.mkdir(parents=True, mode=0o700)
    (directory / "outside.zip").write_bytes(_ZIP)
    assert client.get(_ROUTE).json() == {"archives": []}
    assert client.get(f"{_ROUTE}/outside.zip").status_code == 404


def test_archive_download_does_not_follow_hardlinks(client, paths):
    base = Path(paths.base_dir)
    directory = base / ".backup" / "portable"
    directory.mkdir(parents=True, mode=0o700)
    target = base / "outside.zip"
    target.write_bytes(_ZIP)
    name = "m4b-portable-20261218T001200Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.zip"
    os.link(target, directory / name)
    assert client.get(_ROUTE).json() == {"archives": []}
    assert client.get(f"{_ROUTE}/{name}").status_code == 404


def test_archive_round_trip_with_live_dashboard_marker(client, paths, monkeypatch):
    source = Path(paths.base_dir)
    project = json.dumps({"project": {"compose_project_name": "fixture"}})
    Path(paths.m4b_config).write_text(project, encoding="utf-8")
    key = Fernet.generate_key()
    user_state = MAGIC_PREFIX.encode("ascii") + Fernet(key).encrypt(b"{}")
    Path(paths.user_config).write_bytes(user_state)
    runtime = source / ".m4b"
    runtime.mkdir()
    (runtime / "master.key").write_bytes(key)
    (source / ".data").mkdir()
    (source / ".data/identity").write_bytes(b"fixture device")
    monkeypatch.setenv("M4B_DATA_DIR", str(runtime))
    docker = Mock(return_value="")
    monkeypatch.setattr(portable, "_docker", docker)
    monkeypatch.setattr("money4band.docker.app_state.preserve_legacy_app_state", Mock())
    monkeypatch.setattr(
        "money4band.docker.helper.compose_project_conflicts", lambda *a: False
    )

    created = client.post(_ROUTE)
    assert created.status_code == 200
    data = client.get(f"{_ROUTE}/{created.json()['name']}").content
    with ZipFile(BytesIO(data)) as archive:
        assert not any(name.startswith("files/.backup/") for name in archive.namelist())
    assert docker.call_args_list[0].args[:2] == ("ps", "-q")

    target = source / "destination"
    config = target / "config"
    config.mkdir(parents=True)
    marker = config / ".dashboard.pid"
    marker.write_text(str(os.getpid()), encoding="utf-8")
    target_paths = ConfigPaths(
        config_dir=str(config),
        m4b_config=str(config / "m4b-config.json"),
        user_config=str(config / "user-config.json"),
        base_dir=str(target),
    )
    monkeypatch.setitem(
        server.app.dependency_overrides, get_paths, lambda: target_paths
    )
    monkeypatch.delenv("M4B_DATA_DIR")
    route = f"{_ROUTE}/restore"
    headers = {"Content-Type": "application/zip"}
    assert client.post(route, headers=headers, content=data).json() == {"status": "ok"}
    assert marker.read_text(encoding="utf-8") == str(os.getpid())
    assert (target / ".m4b/master.key").read_bytes() == key
    assert (target / ".data/identity").read_bytes() == b"fixture device"
    assert Path(target_paths.user_config).read_bytes() == user_state
    assert client.post(route, headers=headers, content=data).status_code == 409
    assert Path(target_paths.user_config).read_bytes() == user_state
