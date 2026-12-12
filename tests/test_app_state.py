import json
from pathlib import Path

import pytest

from money4band.docker import app_state


@pytest.mark.parametrize(
    ("app", "key", "target"),
    [
        ("antgain", "antgain-state", "/data/.antgain"),
        ("earnfm", "earnfm-state", "/etc/earnfm"),
        ("packetstream", "packetstream-state", "/root/.packetstream"),
        ("proxylite", "proxylite-state", "/data"),
    ],
)
def test_builtin_device_state_uses_explicit_named_volume(app, key, target):
    catalog = Path(__file__).resolve().parents[1] / "config/catalog/supported"
    entry = json.loads((catalog / f"{app.upper()}.json").read_text(encoding="utf-8"))
    assert {
        "type": "volume",
        "source": key,
        "target": target,
    } in entry["compose_config"]["volumes"]
    assert "volumes" not in entry["compose_config_proxy"]


@pytest.mark.parametrize("service", list(app_state.APP_STATE))
def test_preserve_custom_mount_and_upgrade_saved_defaults(service, tmp_path):
    image, target, key = app_state.APP_STATE[service]
    original = {"image": image + ":latest"}
    if service == "antgain":
        original["volumes"] = [".data/.antgain:/data"]
    saved = tmp_path / "docker-compose.yaml"
    saved.write_text(json.dumps({"services": {service: original}}))
    before = saved.read_bytes()
    with app_state.storage_files([str(saved)]) as files:
        assert len(files) == 2
        override = json.loads(Path(files[1]).read_text())
        assert override["volumes"] == {key: {}}
        assert override["services"][service]["volumes"][0]["target"] == target
    assert saved.read_bytes() == before
    custom = {"image": image + ":latest", "volumes": ["custom:" + target]}
    entry = {"name": service.upper(), "compose_config": custom}
    app_state.upgrade_builtin_storage(entry)
    assert custom["volumes"] == ["custom:" + target]
    saved.write_text(json.dumps({"services": {service: custom}}))
    with app_state.storage_files([str(saved)]) as files:
        assert files == [str(saved)]
    app_state.upgrade_builtin_storage({"name": service, "compose_config": original})
    assert original["volumes"][-1]["source"] == key


@pytest.mark.parametrize("owner", ["", "other"])
def test_foreign_or_unidentified_container_is_never_stopped(
    monkeypatch, tmp_path, owner
):
    def docker(*args, **kwargs):
        if args[0] == "ps":
            return "abc antgain"
        assert args[0] == "inspect"
        return json.dumps(
            {
                "image": "pinors/antgain-cli:latest",
                "status": "running",
                "owner": owner,
                "mounts": [],
            }
        )

    monkeypatch.setattr(app_state, "_docker", docker)
    with pytest.raises(ValueError, match="ownership"):
        app_state.preserve_legacy_app_state("fixture", tmp_path)


@pytest.mark.parametrize("failure", ["snapshot", "compose", "exception"])
def test_restart_only_originally_running_container_on_failure(
    monkeypatch, tmp_path, failure
):
    calls = []

    def snapshot(*args, **kwargs):
        if failure == "snapshot":
            raise ValueError("snapshot failed")

    monkeypatch.setattr(
        app_state,
        "_legacy_containers",
        lambda *a, **k: iter(
            [
                ("active", "running", "/data", "second"),
                ("stopped", "exited", "/data", "first"),
            ]
        ),
    )
    monkeypatch.setattr(app_state, "_snapshot", snapshot)
    monkeypatch.setattr(app_state, "_docker", lambda *args, **k: calls.append(args))

    def compose(*args, **kwargs):
        if failure == "exception":
            raise RuntimeError("compose interrupted")
        return 1

    if failure == "compose":
        assert app_state.run_with_state("fixture", tmp_path, compose, [], False) == 1
    else:
        with pytest.raises((ValueError, RuntimeError)):
            app_state.run_with_state("fixture", tmp_path, compose, [], False)
    assert calls == [("stop", "active"), ("start", "active")]


def test_docker_reads_complete_tar_from_inherited_descriptor(monkeypatch):
    import io
    import os
    import tarfile

    labels = {}
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        entry = tarfile.TarInfo("./device")
        entry.size = 3
        archive.addfile(entry, io.BytesIO(b"abc"))

    def docker(*args, stdin=None, stdout=None, **kwargs):
        if args[0] == "cp":
            os.write(stdout.fileno(), payload.getvalue())
        elif args[:2] == ("volume", "create"):
            labels.update(arg.split("=", 1) for arg in args if "=" in arg)
        elif args[:2] == ("volume", "inspect"):
            return json.dumps(labels)
        elif args[0] == "run":
            assert (
                os.read(stdin.fileno(), len(payload.getvalue())) == payload.getvalue()
            )
        else:
            assert args[:2] == ("volume", "ls")
        return ""

    monkeypatch.setattr(app_state, "_docker", docker)
    app_state._snapshot("test", "abc", "/data", "sample", use_sudo=False)
    assert labels["com.docker.compose.volume"] == "sample"


def test_catalog_nested_volumes_have_a_managed_parent():
    catalog = Path(__file__).resolve().parents[1] / "config/catalog/supported"
    nested = {}
    for path in catalog.glob("*.json"):
        entry = json.loads(path.read_text(encoding="utf-8"))
        service = entry["name"].lower()
        for section in ("compose_config", "compose_config_proxy"):
            mounts = entry.get(section, {}).get("volumes", [])
            for mount in mounts:
                if isinstance(mount, str):
                    source, target, *_ = mount.split(":")
                elif mount["type"] == "bind":
                    source, target = mount["source"], mount["target"]
                else:
                    continue
                for child in mounts:
                    if (
                        isinstance(child, dict)
                        and child["type"] == "volume"
                        and child["target"].startswith(target + "/")
                    ):
                        assert app_state.APP_STATE[service][1:] == (
                            child["target"],
                            child["source"],
                        )
                        nested[service] = (source, target)
    assert nested == app_state.PARENT_BINDS
