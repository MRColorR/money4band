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

from money4band.api import _deps, server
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
def test_update_from_forwarding_proxy_requires_auth(client, monkeypatch, header):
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

    assert response.status_code == 401
    updater.assert_not_called()
    accepted = client.post(
        "/api/update/apply",
        headers={**_AUTH, header: "127.0.0.1"},
        json={"version": "5.1.2"},
    )
    assert accepted.status_code == 200
    updater.assert_called_once_with("5.1.2")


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


@pytest.mark.parametrize("auth", ["bearer", "session"])
def test_authenticated_remote_can_use_backup_and_release_actions(
    paths, monkeypatch, auth
):
    monkeypatch.setattr(server, "_exposed", True)
    monkeypatch.setattr(server, "_get_session_salt", lambda: b"fixture-salt")
    monkeypatch.setattr(server, "_scoped_containers", AsyncMock(side_effect=OSError))
    updater = Mock(return_value=True)
    monkeypatch.setattr("money4band.updater.apply_update", updater)
    monkeypatch.setattr(
        "money4band.api.router_update.load_m4b_config", lambda: {"project": {}}
    )
    lan = TestClient(server.app, base_url="http://m4b.test", client=("192.0.2.5", 1))

    def run(base, project, user, archive, *, operation, dashboard_pid):
        if operation == "backup":
            archive.write_bytes(_ZIP)
        else:
            assert archive.read_bytes() == _ZIP

    manager = _mock_manager(monkeypatch, run)
    name = "m4b-portable-20261218T001200Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.zip"
    for method, route in (
        ("GET", _ROUTE),
        ("POST", _ROUTE),
        ("GET", f"{_ROUTE}/{name}"),
        ("POST", f"{_ROUTE}/restore"),
        ("POST", "/api/update/apply"),
    ):
        assert lan.request(method, route).status_code == 401
    manager.assert_not_called()

    if auth == "session":
        assert (
            lan.post("/api/auth/login", json={"token": "fixture-key"}).status_code
            == 200
        )
    else:
        lan.headers.update(_AUTH)

    status = lan.get("/api/status").json()
    assert status["dashboard_access"] == "network"
    assert status["capabilities"]["portable_backups"] is True
    assert lan.get(_ROUTE).status_code == 200
    assert (
        lan.post(_ROUTE, headers={"Origin": "https://other.invalid"}).status_code == 403
    )
    manager.assert_not_called()
    backup = lan.post(_ROUTE, headers={"Origin": "http://m4b.test"})
    assert backup.status_code == 200
    archive = backup.json()
    assert lan.get(_ROUTE).json() == {"archives": [archive]}
    assert lan.get(f"{_ROUTE}/{archive['name']}").content == _ZIP
    assert (
        lan.post(
            f"{_ROUTE}/restore",
            headers={"Origin": "http://m4b.test", "Content-Type": "application/zip"},
            content=_ZIP,
        ).status_code
        == 200
    )
    assert manager.call_count == 2
    for version in ("5.2.0", "5.1.2"):
        assert lan.post(
            "/api/update/apply",
            headers={"Origin": "http://m4b.test"},
            json={"version": version},
        ).json() == {"status": "ok", "updated_to": version}
    assert [call.args[0] for call in updater.call_args_list] == ["5.2.0", "5.1.2"]


def test_forwarded_portable_requests_without_key_cannot_use_local_access(
    client, monkeypatch
):
    monkeypatch.setattr(server, "_api_key", "")
    monkeypatch.setattr(server, "_scoped_containers", AsyncMock(side_effect=OSError))
    headers = {"X-Forwarded-For": "127.0.0.1"}
    assert client.get(_ROUTE).status_code == 200
    assert client.get(_ROUTE, headers=headers).status_code == 401
    assert (
        client.get("/api/status", headers=headers).json()["capabilities"][
            "portable_backups"
        ]
        is False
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


@pytest.mark.parametrize("exposed", [False, True])
def test_archive_round_trip_with_live_dashboard_marker(
    client, paths, monkeypatch, exposed
):
    source = Path(paths.base_dir)
    project = json.dumps({"project": {"compose_project_name": "fixture"}})
    Path(paths.m4b_config).write_text(project, encoding="utf-8")
    key = Fernet.generate_key()
    user_state = MAGIC_PREFIX.encode("ascii") + Fernet(key).encrypt(b"{}")
    Path(paths.user_config).write_bytes(user_state)
    runtime = source / ".m4b"
    runtime.mkdir()
    (runtime / "master.key").write_bytes(key)
    (runtime / "dashboard-bootstrap-fixture.key").write_text(
        "temporary-dashboard-secret", encoding="utf-8"
    )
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
        assert "files/.m4b/dashboard-bootstrap-fixture.key" not in archive.namelist()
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
    if exposed:
        from money4band.dashboard.setup import ensure_api_key_on_disk

        monkeypatch.setattr(server, "_config_dir", "")
        monkeypatch.setattr(server, "_bootstrap_session_salt", None, raising=False)
        monkeypatch.setattr(_deps, "_paths", ConfigPaths())
        monkeypatch.setenv("M4B_DATA_DIR", str(target / ".m4b"))
        server.configure(str(config), str(target))
        monkeypatch.setattr(server, "_exposed", True)
        bootstrap_key = server.regenerate_api_key(str(config))
        assert bootstrap_key
        assert ensure_api_key_on_disk(str(config)) == bootstrap_key
        assert not Path(target_paths.user_config).exists()
        client = TestClient(
            server.app, base_url="http://m4b.test", client=("192.0.2.5", 1)
        )
        assert client.post(route, headers=headers, content=data).status_code == 401
        assert (
            client.post("/api/auth/login", json={"token": bootstrap_key}).status_code
            == 200
        )
        assert not (target / ".m4b/session.salt").exists()
    assert client.post(route, headers=headers, content=data).json() == {"status": "ok"}
    assert marker.read_text(encoding="utf-8") == str(os.getpid())
    assert (target / ".m4b/master.key").read_bytes() == key
    assert (target / ".data/identity").read_bytes() == b"fixture device"
    assert Path(target_paths.user_config).read_bytes() == user_state
    assert client.post(route, headers=headers, content=data).status_code == 409
    assert Path(target_paths.user_config).read_bytes() == user_state
