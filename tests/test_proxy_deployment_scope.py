"""Local deployment paths must stay inside the Money4Band installation."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from money4band.docker import stack_files
from money4band.docker import stop as docker_stop


def _link(alias: Path, target: Path) -> None:
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("This test environment does not permit directory symlinks")


def test_proxy_stop_only_selects_real_installation_children(tmp_path, monkeypatch):
    base = tmp_path / "install"
    proxies = base / "m4b_proxy_instances"
    local = proxies / "local"
    external = tmp_path / "unmanaged"
    local.mkdir(parents=True)
    external.mkdir()
    (local / "docker-compose.yaml").write_text("services: {}", encoding="utf-8")
    (external / "docker-compose.yaml").write_text("services: {}", encoding="utf-8")
    _link(proxies / "unmanaged", external)
    alias = tmp_path / "install-alias"
    _link(alias, base)
    stop = Mock(return_value=True)
    monkeypatch.setattr(docker_stop, "stop_stack", stop)

    assert docker_stop.stop_proxy_instances(str(alias / proxies.name))
    assert [call.args[1] for call in stop.call_args_list] == ["local"]


def test_publish_validates_every_path_before_replacing_any_file(tmp_path, monkeypatch):
    base = tmp_path / "install"
    base.mkdir()
    external = tmp_path / "unmanaged"
    external.mkdir()
    instances = base / "m4b_proxy_instances"
    instances.mkdir()
    _link(instances / "unmanaged", external)
    staged = tmp_path / "staged"
    child = staged / instances.name / "unmanaged"
    child.mkdir(parents=True)
    (staged / "docker-compose.yaml").write_text("services: {}", encoding="utf-8")
    (child / "docker-compose.yaml").write_text("services: {}", encoding="utf-8")
    replace = Mock(side_effect=AssertionError("Deployment tried to publish a file"))
    monkeypatch.setattr(Path, "replace", replace)

    with pytest.raises(ValueError, match="within this Money4Band installation"):
        stack_files._publish(staged, base, tmp_path / "backup")
    replace.assert_not_called()
