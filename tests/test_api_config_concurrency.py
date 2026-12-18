"""Regression coverage for config saves during a stack apply."""

import asyncio
import json
from subprocess import CompletedProcess
from threading import Event

import httpx
import pytest
from fastapi import FastAPI

from money4band.api import router_config, router_import, router_stack, server
from money4band.api._deps import ConfigPaths, get_paths
from money4band.core.dumper import write_json
from money4band.core.loader import load_json_config


@pytest.mark.parametrize(
    "operation", ["config", "import", "container action", "cancelled stack"]
)
def test_stack_apply_serializes_other_mutations(tmp_path, monkeypatch, operation):
    user = tmp_path / "user-config.json"
    initial = {"apps": {"probe": {"token": "old"}}, "proxies": {"enabled": False}}
    user.write_text(json.dumps(initial), encoding="utf-8")
    (tmp_path / "m4b-config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("M4B_DATA_DIR", str(tmp_path / "runtime"))
    paths = ConfigPaths(
        base_dir=str(tmp_path),
        user_config=str(user),
        app_config=str(tmp_path / "m4b-config.json"),
        m4b_config=str(tmp_path / "m4b-config.json"),
    )
    monkeypatch.setattr("money4band.api._deps._paths", paths)

    container_action = operation in {"container action", "cancelled stack"}
    generating = Event()
    publish = Event()
    measuring = []
    actions = []

    def prepare(_project, _catalog, config, _directory):
        generating.set()
        assert publish.wait(5)
        config["proxies"]["instance_projects"] = []

    def start(**_kwargs):
        actions.append("stack start")
        measuring.append(load_json_config(str(user))["apps"]["probe"]["token"])
        return True

    def fake_import(*_args, initial_config=None):
        assert initial_config is None
        config = load_json_config(str(user))
        config["apps"]["probe"]["token"] = "new"
        write_json(config, str(user), encrypt=True)

        class Result:
            def preview(self):
                return {}

        return Result()

    def fake_docker(*args):
        if args[0] == "ps":
            actions.append("list containers")
            identity = "1" * 64
            row = (
                identity,
                "probe",
                "Up",
                "running",
                "",
                "money4band",
                "probe",
                str(tmp_path),
            )
            return CompletedProcess(args, 0, "\t".join(row), "")
        assert args == ("stop", "1" * 64)
        actions.append("container stop")
        return CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(server, "_run_docker_sync", fake_docker)
    monkeypatch.setattr(
        "money4band.core.loader.load_app_config_with_overlays", lambda *a, **k: {}
    )
    monkeypatch.setattr("money4band.docker.stack_files.prepare_stack_files", prepare)
    monkeypatch.setattr(
        "money4band.docker.start.check_saved_proxy_stacks", lambda *a, **k: None
    )
    monkeypatch.setattr("money4band.docker.start.start_all_stacks", start)
    monkeypatch.setattr(router_import, "apply_setup_import", fake_import)

    app = FastAPI()
    app.include_router(router_config.router)
    app.include_router(router_import.router)
    app.include_router(router_stack.router)
    app.add_api_route(
        "/api/action/{container}/{action}", server.container_action, methods=["POST"]
    )
    app.dependency_overrides[get_paths] = lambda: paths
    save_entered = asyncio.Event()

    @app.middleware("http")
    async def record_request(request, call_next):
        if request.url.path != "/api/stack/start":
            save_entered.set()
        return await call_next(request)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            start_request = asyncio.create_task(client.post("/api/stack/start"))
            try:
                assert await asyncio.to_thread(generating.wait, 5)
                if operation == "import":
                    request = client.post(
                        "/api/import/save",
                        json={"source": "synthetic", "content": "synthetic"},
                    )
                elif container_action:
                    if operation == "cancelled stack":
                        start_request.cancel()
                    request = client.post("/api/action/probe/stop")
                else:
                    request = client.put(
                        "/api/config/user",
                        json={"data": {"apps": {"probe": {"token": "new"}}}},
                    )
                save_request = asyncio.create_task(request)
                await asyncio.wait_for(save_entered.wait(), timeout=5)
                await asyncio.wait([save_request], timeout=0.25)
            finally:
                publish.set()
            saved = await asyncio.wait_for(save_request, timeout=5)
            assert saved.status_code == 200
            if operation == "cancelled stack":
                with pytest.raises(asyncio.CancelledError):
                    await start_request
            else:
                started = await asyncio.wait_for(start_request, timeout=5)
                assert started.status_code == 200

    asyncio.run(exercise())

    final = load_json_config(str(user))
    if container_action:
        assert actions == ["stack start", "list containers", "container stop"]
        assert final["apps"]["probe"]["token"] == "old"
    else:
        assert final["apps"]["probe"]["token"] == "new"
    assert final["proxies"]["instance_projects"] == []
    assert measuring == ["old"]
