import pytest

from money4band.docker import stack_files
from money4band.network.proxy_policy import ProxyPolicyError


def test_rejected_second_proxy_leaves_saved_main_and_children_intact(
    tmp_path, monkeypatch
):
    compose = tmp_path / "docker-compose.yaml"
    compose.write_text("previous")
    child = tmp_path / "m4b_proxy_instances" / "old" / "user-config.json"
    child.parent.mkdir(parents=True)
    child.write_text("previous child")

    def main_files(_project, _catalog, _config, filename, **_kwargs):
        from pathlib import Path

        Path(filename).write_text("candidate")

    def reject_second_proxy(*_args, **kwargs):
        from pathlib import Path

        written = (
            Path(kwargs.get("output_dir", kwargs["instances_dir"]))
            / "old"
            / "user-config.json"
        )
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text("candidate child")
        raise ProxyPolicyError("synthetic blocked app")

    monkeypatch.setattr(stack_files, "assemble_docker_compose", main_files)
    monkeypatch.setattr(stack_files, "generate_env_file", main_files)
    monkeypatch.setattr(stack_files, "setup_multiproxy_instances", reject_second_proxy)
    config = {
        "resource_limits": {"app_cpu_limit_big": 1},
        "proxies": {"enabled": True, "urls": ["one", "two"]},
    }
    with pytest.raises(ProxyPolicyError, match="blocked app"):
        stack_files.prepare_stack_files({}, {}, config, tmp_path)
    assert compose.read_text() == "previous"
    assert child.read_text() == "previous child"
    assert not (tmp_path / ".env").exists()


def test_owned_project_refuses_a_second_installation_even_when_names_match(
    tmp_path, monkeypatch
):
    from subprocess import CompletedProcess

    from money4band.docker.helper import compose_project_conflicts

    here = tmp_path / "here"
    other = tmp_path / "other"
    monkeypatch.setattr(
        "money4band.docker.helper.subprocess.run",
        lambda *args, **kwargs: CompletedProcess(
            [], 0, stdout=f"{here}\n{other}\n", stderr=""
        ),
    )
    assert compose_project_conflicts("same", str(here))


def test_same_project_with_no_owner_is_a_conflict(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    from money4band.docker.helper import compose_project_conflicts

    monkeypatch.setattr(
        "money4band.docker.helper.subprocess.run",
        lambda *args, **kwargs: CompletedProcess([], 0, stdout="\n", stderr=""),
    )
    assert compose_project_conflicts("same", str(tmp_path))
