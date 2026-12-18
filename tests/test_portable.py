import json
import os
import tarfile
from zipfile import ZipFile

import pytest
from cryptography.fernet import Fernet

from money4band.core import portable
from money4band.core.crypto import MAGIC_PREFIX


def _source(base):
    base.mkdir()
    (base / "config").mkdir()
    (base / "config/m4b-config.json").write_text(
        json.dumps({"project": {"compose_project_name": "fixture"}}), encoding="utf-8"
    )
    (base / "config/user-config.json").write_bytes(b"fixture-encrypted-config")
    (base / ".data").mkdir()
    (base / ".data/identity").write_bytes(b"fixture-bind")
    (base / ".m4b").mkdir()
    (base / ".m4b/master.key").write_bytes(b"fixture-key")
    (base / ".env").write_bytes(b"generated-credential")
    return base


@pytest.fixture
def fake_docker(monkeypatch):
    existing = {}
    running = set()
    labels = {}

    def docker(*args, stdin=None, stdout=None):
        if args[:2] in {("ps", "-aq"), ("ps", "-q")}:
            return "container" if running else ""
        if args[:2] == ("volume", "ls"):
            if "--filter" in args:
                project = args[-1].split("=")[-1]
                return "\n".join(n for n in existing if n.split("_")[0] == project)
            return "\n".join(existing)
        if args[:2] == ("volume", "inspect"):
            name = args[-1]
            return json.dumps(
                {
                    "Name": name,
                    "Driver": "local",
                    "Labels": {
                        "com.docker.compose.project": name.split("_")[0],
                        "com.docker.compose.volume": name.split("_", 1)[1],
                        **labels.get(name, {}),
                    },
                }
            )
        if args[:2] == ("volume", "create"):
            existing[args[-1]] = b""
            labels[args[-1]] = dict(
                arg.split("=", 1) for arg in args[2:-1] if "=" in arg
            )
            return args[-1]
        if args[:2] == ("volume", "rm"):
            del existing[args[-1]]
            return args[-1]
        mount = next(word for word in args if word.startswith("type=volume,"))
        name = mount.split("source=")[1].split(",")[0]
        if stdout:
            with tarfile.open(fileobj=stdout, mode="w") as archive:
                from io import BytesIO

                entry = tarfile.TarInfo("device")
                entry.size = len(existing[name])
                archive.addfile(entry, BytesIO(existing[name]))
        else:
            with tarfile.open(fileobj=stdin, mode="r") as archive:
                body = archive.extractfile("device")
                assert body is not None
                existing[name] = body.read()
        return ""

    monkeypatch.setattr("money4band.docker.app_state._docker", lambda *a, **kw: "")
    monkeypatch.setattr(
        "money4band.docker.helper.compose_project_conflicts", lambda *a: False
    )
    monkeypatch.setattr(portable, "_docker", docker)
    return existing, running


def test_installation_round_trip_preserves_bind_key_and_volume(tmp_path, fake_docker):
    existing, _ = fake_docker
    existing["fixture_urnetwork-state"] = b"fixture-state"
    source = _source(tmp_path / "source")
    (source / ".data/.env").write_bytes(b"provider-state")
    profile = source / "config/profiles/default"
    profile.mkdir(parents=True)
    (profile / ".env").write_bytes(b"profile-state")
    for name in (".setup_progress.json", ".alternate.json.setup_progress.json"):
        (source / "config" / name).write_bytes(b"fixture-encrypted-draft")
    archive = tmp_path / "backup.zip"
    portable.export_installation(source, source / ".m4b", archive)
    with ZipFile(archive) as saved:
        assert "files/.env" not in saved.namelist()
        assert not any(
            name.endswith(".setup_progress.json") for name in saved.namelist()
        )
    existing.clear()
    target = tmp_path / "destination"
    target.mkdir()
    portable.restore_installation(target, archive)
    assert (target / ".data/identity").read_bytes() == b"fixture-bind"
    assert (target / ".data/.env").read_bytes() == b"provider-state"
    assert (target / "config/profiles/default/.env").read_bytes() == b"profile-state"
    assert (target / ".m4b/master.key").read_bytes() == b"fixture-key"
    assert (
        target / "config/user-config.json"
    ).read_bytes() == b"fixture-encrypted-config"
    assert existing == {"fixture_urnetwork-state": b"fixture-state"}


def test_portable_key_must_match_config(tmp_path, fake_docker):
    source = _source(tmp_path / "source")
    config = source / "config/user-config.json"
    key = Fernet.generate_key()
    config.write_bytes(MAGIC_PREFIX.encode("ascii") + Fernet(key).encrypt(b"{}"))
    archive = tmp_path / "backup.zip"
    with pytest.raises(ValueError, match="cannot unlock"):
        portable.export_installation(source, source / ".m4b", archive)
    assert not archive.exists()

    (source / ".m4b/master.key").write_bytes(key)
    portable.export_installation(source, source / ".m4b", archive)
    target = tmp_path / "destination"
    target.mkdir()
    portable.restore_installation(target, archive)
    assert (target / ".m4b/master.key").read_bytes() == key
    if os.name != "nt":
        assert archive.stat().st_mode & 0o777 == 0o600
        assert (target / ".m4b/master.key").stat().st_mode & 0o777 == 0o600


def test_backup_refuses_running_project_and_leaves_existing_file(tmp_path, fake_docker):
    _, running = fake_docker
    running.add("fixture")
    source = _source(tmp_path / "source")
    archive = tmp_path / "backup.zip"
    with pytest.raises(ValueError, match="Stop"):
        portable.export_installation(source, source / ".m4b", archive)
    assert not archive.exists()


def test_restore_refuses_archive_traversal(tmp_path, fake_docker):
    archive = tmp_path / "unsafe.zip"
    with ZipFile(archive, "w") as saved:
        saved.writestr(
            "manifest.json",
            json.dumps({"version": 1, "projects": ["fixture"], "volumes": []}),
        )
        saved.writestr("files/config/../../outside", b"fixture-unsafe")
    target = tmp_path / "destination"
    target.mkdir()
    with pytest.raises(ValueError, match="Unsafe"):
        portable.restore_installation(target, archive)
    assert not (tmp_path / "outside").exists()


def test_restore_never_overwrites_a_volume(tmp_path, fake_docker):
    existing, _ = fake_docker
    existing["fixture_urnetwork-state"] = b"exported"
    source = _source(tmp_path / "source")
    archive = tmp_path / "backup.zip"
    portable.export_installation(source, source / ".m4b", archive)
    existing["fixture_urnetwork-state"] = b"already there"
    target = tmp_path / "destination"
    target.mkdir()
    with pytest.raises(ValueError, match="already exists"):
        portable.restore_installation(target, archive)
    assert existing["fixture_urnetwork-state"] == b"already there"
    assert not (target / "config").exists()


def test_failed_volume_restore_keeps_destination_retriable(
    tmp_path, fake_docker, monkeypatch
):
    existing, _ = fake_docker
    existing["fixture_urnetwork-state"] = b"fixture-state"
    source = _source(tmp_path / "source")
    archive = tmp_path / "backup.zip"
    portable.export_installation(source, source / ".m4b", archive)
    existing.clear()
    target = tmp_path / "destination"
    target.mkdir()
    docker = portable._docker

    def fail_restore(*args, stdin=None, stdout=None):
        if stdin:
            raise ValueError("fixture failure while importing a volume")
        return docker(*args, stdin=stdin, stdout=stdout)

    monkeypatch.setattr(portable, "_docker", fail_restore)
    with pytest.raises(ValueError, match="fixture failure"):
        portable.restore_installation(target, archive)
    assert existing == {}
    assert not (target / "config").exists()
    monkeypatch.setattr("money4band.docker.app_state._docker", lambda *a, **kw: "")
    monkeypatch.setattr(
        "money4band.docker.helper.compose_project_conflicts", lambda *a: False
    )
    monkeypatch.setattr(portable, "_docker", docker)
    portable.restore_installation(target, archive)
    assert existing["fixture_urnetwork-state"] == b"fixture-state"


def test_export_accepts_stopped_containers_but_restore_refuses_them(
    tmp_path, fake_docker, monkeypatch
):
    docker = portable._docker

    def stopped(*args, **kwargs):
        if args[:2] == ("ps", "-aq"):
            return "old-container"
        return docker(*args, **kwargs)

    monkeypatch.setattr(portable, "_docker", stopped)
    source = _source(tmp_path / "source")
    archive = tmp_path / "backup.zip"
    portable.export_installation(source, source / ".m4b", archive)
    target = tmp_path / "destination"
    target.mkdir()
    with pytest.raises(ValueError, match="Containers still exist"):
        portable.restore_installation(target, archive)


@pytest.mark.parametrize("proxy", [False, True])
def test_restore_nested_volume_parent_only(tmp_path, fake_docker, proxy):
    existing, _ = fake_docker
    source = _source(tmp_path / "source")
    owner = "fixture"
    directory = source
    if proxy:
        owner = "instance"
        directory = source / "m4b_proxy_instances" / owner
        directory.mkdir(parents=True)
        (directory / "m4b-config.json").write_text(
            json.dumps({"project": {"compose_project_name": owner}})
        )
        (directory / "user-config.json").write_bytes(b"fixture")
    parent = directory / ".data/.antgain"
    parent.mkdir(parents=True, mode=0o700)
    sibling = directory / ".data/.bitpingd"
    sibling.mkdir(mode=0o700)
    (parent / "private").write_bytes(b"unchanged")
    existing[f"{owner}_antgain-state"] = b"nested"
    archive = tmp_path / "backup.zip"
    portable.export_installation(source, source / ".m4b", archive)
    existing.clear()
    target = tmp_path / "destination"
    target.mkdir()
    portable.restore_installation(target, archive)
    restored = target / parent.relative_to(source)
    assert (restored / "private").read_bytes() == b"unchanged"
    assert existing == {f"{owner}_antgain-state": b"nested"}
    if os.name != "nt":
        assert restored.stat().st_mode & 0o777 == 0o711
        assert (restored.parent / sibling.name).stat().st_mode & 0o777 == 0o700
        assert (restored / "private").stat().st_mode & 0o777 == (
            parent / "private"
        ).stat().st_mode & 0o777


def test_volume_parent_repair_is_scoped_and_idempotent(tmp_path, monkeypatch):
    parent = tmp_path / ".data/.antgain"
    parent.mkdir(parents=True)
    changes = []
    real_chmod = type(parent).chmod
    monkeypatch.setattr(
        type(parent), "chmod", lambda path, mode: changes.append((path, mode))
    )
    portable._prepare_volume_parent(tmp_path, "unknown-state")
    portable._prepare_volume_parent(tmp_path, "urnetwork-state")
    assert not changes
    if os.name != "nt":
        real_chmod(parent, 0o711)
        portable._prepare_volume_parent(tmp_path, "antgain-state")
        assert not changes


def test_portable_entry_point_rejects_nonstandard_config(tmp_path):
    with pytest.raises(ValueError, match="standard M4B config"):
        portable.run_portable_operation(
            tmp_path,
            tmp_path / "custom.json",
            tmp_path / "config/user-config.json",
            tmp_path / "backup.zip",
            operation="backup",
        )


def test_restore_through_own_dashboard_keeps_its_pid(tmp_path, fake_docker):
    source = _source(tmp_path / "source")
    archive = tmp_path / "backup.zip"
    portable.export_installation(source, source / ".m4b", archive)
    target = tmp_path / "target"
    (target / "config").mkdir(parents=True)
    pid_file = target / "config/.dashboard.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    def restore(dashboard_pid=None):
        portable.run_portable_operation(
            target,
            target / "config/m4b-config.json",
            target / "config/user-config.json",
            archive,
            operation="restore",
            dashboard_pid=dashboard_pid,
        )

    with pytest.raises(ValueError, match="fresh installation"):
        restore()
    with pytest.raises(ValueError, match="fresh installation"):
        restore(os.getpid() + 1)

    existing = target / ".m4b/master.key"
    existing.parent.mkdir()
    existing.write_bytes(b"existing-key")
    with pytest.raises(ValueError, match="fresh installation"):
        restore(os.getpid())
    assert existing.read_bytes() == b"existing-key"
    existing.unlink()

    restore(os.getpid())
    assert pid_file.read_text(encoding="utf-8") == str(os.getpid())
    assert existing.read_bytes() == b"fixture-key"
    assert (target / ".data/identity").read_bytes() == b"fixture-bind"


def test_export_rejects_linked_proxy_before_docker(tmp_path, monkeypatch):
    source = _source(tmp_path / "source")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "m4b-config.json").write_text(
        json.dumps({"project": {"compose_project_name": "linked"}}), encoding="utf-8"
    )
    instances = source / "m4b_proxy_instances"
    instances.mkdir()
    try:
        (instances / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("This test environment does not permit directory symlinks")

    def unexpected_docker(*args, **kwargs):
        pytest.fail("Portable export touched Docker before rejecting the linked proxy")

    monkeypatch.setattr(portable, "_docker", unexpected_docker)
    destination = tmp_path / "archive.zip"
    with pytest.raises(ValueError, match="within this Money4Band installation"):
        portable.export_installation(source, source / ".m4b", destination)
    assert not destination.exists()
