"""Lifecycle notifications follow the user config selected by the caller."""

import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from money4band.api._deps import ConfigPaths, get_paths
from money4band.api.router_stack import router
from money4band.docker import start, stop


@pytest.mark.parametrize("surface", ["menu_and_cli", "api"])
@pytest.mark.parametrize("action,result", [("start", "started"), ("stop", "stopped")])
@pytest.mark.parametrize("enabled", [False, True])
def test_lifecycle_notifies_only_the_selected_installation(
    tmp_path, monkeypatch, surface, action, result, enabled
):
    default_config = tmp_path / "config"
    default_config.mkdir()
    (default_config / "user-config.json").write_text(
        json.dumps({"notifications": {"enabled": True, "url": "default-fixture"}}),
        encoding="utf-8",
    )
    selected_user = tmp_path / "user-selected.json"
    selected_user.write_text(
        json.dumps({"notifications": {"enabled": enabled, "url": "selected-fixture"}}),
        encoding="utf-8",
    )
    selected_project = tmp_path / "m4b-config.json"
    selected_project.write_text(
        json.dumps({"project": {"compose_project_name": "fixture"}}),
        encoding="utf-8",
    )
    (tmp_path / "docker-compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / ".env").write_text("COMPOSE_PROJECT_NAME=fixture\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("money4band.core.paths.install_dir", lambda: tmp_path)
    monkeypatch.setattr("money4band.docker.helper.get_active_profiles", lambda *a: [])
    monkeypatch.setattr("money4band.docker.start.check_saved_proxy_stacks", Mock())
    monkeypatch.setattr("money4band.docker.start.generate_container_url_list", Mock())
    monkeypatch.setattr("money4band.apps.claim_instructions.refresh_claim_keys", Mock())
    monkeypatch.setattr("money4band.docker.start.time.sleep", Mock())
    monkeypatch.setattr(
        "money4band.docker.start.subprocess.run",
        lambda *a, **k: SimpleNamespace(stdout=""),
    )
    for module in (start, stop):
        monkeypatch.setattr(module, "compose_project_conflicts", lambda *a, **k: False)
        monkeypatch.setattr(module, "is_user_root", lambda: True)
        monkeypatch.setattr(module, "run_with_state", lambda *a, **k: 0)
        monkeypatch.setattr(module, "show_spinner", Mock())

    delivered = Event()
    send = Mock(side_effect=lambda *a: delivered.set())
    monkeypatch.setattr("money4band.notifier._send_shoutrrr", send)
    if surface == "api":
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_paths] = lambda: ConfigPaths(
            m4b_config=str(selected_project),
            user_config=str(selected_user),
            base_dir=str(tmp_path),
        )
        with (
            patch(
                "money4band.api.router_stack._regenerate_stack_files", return_value=[]
            ),
            patch("money4band.api._deps.load_app_config", return_value={}),
            TestClient(app) as client,
        ):
            assert client.post(f"/api/stack/{action}").status_code == 200
    else:
        module = start if action == "start" else stop
        assert module.main(
            str(selected_project),
            str(selected_project),
            str(selected_user),
            skip_questions=True,
        )

    if enabled:
        assert delivered.wait(1)
        send.assert_called_once_with(
            "selected-fixture",
            f"[M4B] Stack 'fixture' {result} successfully.",
        )
    else:
        assert not delivered.wait(0.1)
        send.assert_not_called()


@pytest.mark.parametrize("action,expected", [("start", False), ("stop", True)])
def test_missing_deployment_artifacts_never_pause_with_yes(
    action, expected, tmp_path, monkeypatch
):
    module = start if action == "start" else stop
    selected_config = tmp_path / "fixture.json"
    selected_config.write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(start, "check_saved_proxy_stacks", Mock())
    pause = Mock()
    monkeypatch.setattr("money4band.ui.prompt.pause", pause)
    monkeypatch.setattr(stop, "pause", pause)
    assert (
        module.main(
            str(selected_config),
            str(selected_config),
            str(selected_config),
            skip_questions=True,
        )
        is expected
    )
    pause.assert_not_called()


@pytest.mark.parametrize(
    "module,operation", [(start, "start_all_stacks"), (stop, "stop_all_stacks")]
)
@pytest.mark.parametrize("env_file", [".env", ".env.meta"])
def test_cli_rejects_artifacts_from_another_selected_project(
    module, operation, env_file, tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "selected.json"
    config.write_text(
        '{"project": {"compose_project_name": "selected_project"}}', encoding="utf-8"
    )
    (tmp_path / "docker-compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / env_file).write_text(
        "COMPOSE_PROJECT_NAME=other_project\n", encoding="utf-8"
    )
    monkeypatch.setattr(start, "check_saved_proxy_stacks", Mock())
    dispatch = Mock(return_value=True)
    monkeypatch.setattr(module, operation, dispatch)
    assert not module.main(str(config), str(config), str(config), skip_questions=True)
    dispatch.assert_not_called()
    output = capsys.readouterr().out
    assert "other_project" in output and "selected_project" in output
