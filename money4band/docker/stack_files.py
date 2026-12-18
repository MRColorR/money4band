"""Prepare managed deployment files without contacting running stacks."""

from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from typing import Any

from money4band.docker.generator import assemble_docker_compose, generate_env_file
from money4band.docker.helper import require_local_deployment_path
from money4band.network.multiproxy import setup_multiproxy_instances
from money4band.system.detector import calculate_resource_limits


def _publish(source: Path, destination: Path, backup: Path) -> None:
    files = [path for path in sorted(source.rglob("*")) if path.is_file()]
    for path in files:
        require_local_deployment_path(destination / path.relative_to(source))
    updated: list[tuple[Path, Path, bool]] = []
    try:
        for path in files:
            relative = path.relative_to(source)
            target = destination / relative
            previous = backup / relative
            existed = target.is_file()
            if existed:
                previous.parent.mkdir(parents=True, exist_ok=True)
                copy2(target, previous)
            target.parent.mkdir(parents=True, exist_ok=True)
            path.replace(target)
            updated.append((target, previous, existed))
    except OSError:
        for target, previous, existed in reversed(updated):
            if existed:
                previous.replace(target)
            else:
                target.unlink()
        raise


def prepare_stack_files(
    project: dict[str, Any],
    catalog: dict[str, Any],
    config: dict[str, Any],
    base_dir: str | Path = ".",
    *,
    instances_folder: str = "m4b_proxy_instances",
) -> None:
    base = Path(base_dir).resolve()
    if not instances_folder or Path(instances_folder).name != instances_folder:
        raise ValueError("Invalid local proxy instance folder name.")
    if not config.get("resource_limits"):
        calculate_resource_limits(config, m4b_config=project)
    proxies = config.setdefault("proxies", {})
    urls = proxies.get("urls")
    enabled = proxies.get("enabled")
    current = proxies.get("instance_projects")
    if enabled and urls:
        proxies["url"] = urls[-1]
    if enabled and not proxies.get("url"):
        from money4band.network.proxy_policy import ProxyPolicyError

        raise ProxyPolicyError("Proxy mode requires a configured proxy URL.")

    with TemporaryDirectory(prefix=".m4b-stack-", dir=base) as scratch:
        staging = Path(scratch) / "generated"
        staging.mkdir()
        assemble_docker_compose(
            project,
            catalog,
            config,
            str(staging / "docker-compose.yaml"),
            is_main_instance=True,
        )
        generate_env_file(
            project, catalog, config, str(staging / ".env"), is_main_instance=True
        )
        if not enabled:
            current = []
        elif urls is not None:
            current = (
                setup_multiproxy_instances(
                    config,
                    catalog,
                    project,
                    urls[:-1],
                    reconcile=True,
                    instances_dir=str(base / instances_folder),
                    output_dir=str(staging / instances_folder),
                )
                if len(urls) > 1
                else []
            )
        instructions = sorted(staging.rglob("claim_instructions_*.txt"))
        _publish(staging, base, Path(scratch) / "backup")
        for path in instructions:
            print(f"Setup instructions saved: {base / path.relative_to(staging)}")
    if current is not None:
        proxies["instance_projects"] = current
