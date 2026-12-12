"""Preserve local device identities from installations with older storage layouts."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import IO, Any

import yaml

from money4band.core.portable import _HELPER, _validate_tar

logger = logging.getLogger(__name__)

# service: (image repository, container directory, Compose volume key)
APP_STATE = {
    "antgain": ("pinors/antgain-cli", "/data/.antgain", "antgain-state"),
    "earnfm": ("earnfm/earnfm-client", "/etc/earnfm", "earnfm-state"),
    "packetstream": (
        "packetstream/psclient",
        "/root/.packetstream",
        "packetstream-state",
    ),
    "proxylite": ("proxylite/proxyservice", "/data", "proxylite-state"),
}
# Built-in parent binds retained alongside a nested device volume.
PARENT_BINDS = {"antgain": (".data/.antgain", "/data")}
_SOURCE_LABEL = "org.money4band.legacy-state-source"
_READY = ".m4b-state-ready"


def upgrade_builtin_storage(entry: dict[str, Any]) -> None:
    """Upgrade unchanged catalog defaults from earlier installations."""
    service = entry.get("name", "").lower()
    if service not in APP_STATE:
        return
    image, target, key = APP_STATE[service]
    compose = entry.get("compose_config") or {}
    if compose.get("image") != f"{image}:latest":
        return
    parent = PARENT_BINDS.get(service)
    previous = [":".join(parent)] if parent else []
    if (not parent and "volumes" in compose) or compose.get("volumes", []) != previous:
        return
    compose["volumes"] = [
        *previous,
        {"type": "volume", "source": key, "target": target},
    ]


@contextmanager
def storage_files(files: list[str]) -> Iterator[list[str]]:
    """Supply missing storage to saved stacks without rewriting user YAML."""
    services = {}
    volumes: dict[str, dict] = {}
    for filename in files:
        path = Path(filename)
        if not path.is_file():
            continue
        model = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
        for service, config in (model.get("services") or {}).items():
            if service not in APP_STATE or not config:
                continue
            original = config.get("volumes", [])
            upgrade_builtin_storage({"name": service, "compose_config": config})
            if config.get("volumes", []) != original:
                mount = config["volumes"][-1]
                services[service] = {"volumes": [mount]}
                volumes[mount["source"]] = {}
            elif service in services:
                target = APP_STATE[service][1]
                overridden = any(
                    mount.get("target") == target
                    if isinstance(mount, dict)
                    else target in mount.split(":")
                    for mount in original
                )
                if "image" in config or overridden:
                    services.pop(service)
                    volumes.pop(APP_STATE[service][2], None)
    if not services:
        yield files
        return
    with TemporaryDirectory(prefix="m4b-storage-") as directory:
        override = Path(directory) / "storage.json"
        override.write_text(
            json.dumps({"services": services, "volumes": volumes}), encoding="utf-8"
        )
        yield [*files, str(override)]


def _docker(
    *args: str,
    use_sudo: bool,
    stdin: IO[bytes] | None = None,
    stdout: IO[bytes] | None = None,
    missing_path_ok: bool = False,
) -> str | None:
    command = ["sudo", "-n", "docker"] if use_sudo else ["docker"]
    result = subprocess.run(
        [*command, *args],
        stdin=stdin,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=120,
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        if missing_path_ok and "could not find the file" in detail.lower():
            return None
        raise ValueError(f"Docker {args[0]} failed: {detail or result.returncode}")
    return (result.stdout or b"").decode().strip()


def _legacy_containers(
    project: str, directory: Path, *, use_sudo: bool
) -> Iterator[tuple[str, str, str, str]]:
    containers = _docker(
        "ps",
        "-a",
        "--no-trunc",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--format",
        '{{.ID}} {{.Label "com.docker.compose.service"}}',
        use_sudo=use_sudo,
    )
    for row in (containers or "").splitlines():
        container, _, service = row.partition(" ")
        if service not in APP_STATE:
            continue
        image, target, key = APP_STATE[service]
        data = _docker(
            "inspect",
            "--type",
            "container",
            "--format",
            '{"image":{{json .Config.Image}},"status":{{json .State.Status}},"mounts":{{json .Mounts}},'
            '"owner":{{json (index .Config.Labels "com.docker.compose.project.working_dir")}},'
            '"oneoff":{{json (index .Config.Labels "com.docker.compose.oneoff")}}}',
            container,
            use_sudo=use_sudo,
        )
        metadata = json.loads(data or "{}")
        repository = metadata["image"].split("@", 1)[0].split(":")[0]
        if repository.removeprefix("docker.io/") != image:
            continue
        if str(metadata.get("oneoff")).lower() == "true":
            continue
        owner = metadata.get("owner")
        if not owner or Path(owner).resolve() != directory.resolve():
            raise ValueError(f"Cannot confirm ownership of {service} in {project}.")
        covering = [
            mount
            for mount in metadata.get("mounts") or []
            if target == mount["Destination"]
            or target.startswith(mount["Destination"].rstrip("/") + "/")
        ]
        if covering:
            closest = max(covering, key=lambda mount: len(mount["Destination"]))
            if closest["Type"] != "volume" or not re.fullmatch(
                r"[a-f0-9]{64}", closest.get("Name", "")
            ):
                continue
        yield container, metadata["status"], target, key


def _snapshot(
    project: str, container: str, target: str, key: str, *, use_sudo: bool
) -> None:
    name = f"{project}_{key}"
    labels = {
        "com.docker.compose.project": project,
        "com.docker.compose.volume": key,
        _SOURCE_LABEL: container,
    }

    def owns_volume() -> bool:
        raw = _docker(
            "volume", "inspect", "--format", "{{json .Labels}}", name, use_sudo=use_sudo
        )
        actual: dict[str, Any] = json.loads(raw or "{}") or {}
        return all(actual.get(label) == value for label, value in labels.items())

    def volume_helper(*command: str, stdin: IO[bytes] | None = None) -> str | None:
        return _docker(
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--mount",
            f"type=volume,source={name},target=/state,volume-nocopy",
            _HELPER,
            *command,
            use_sudo=use_sudo,
            stdin=stdin,
        )

    existing = _docker("volume", "ls", "-q", use_sudo=use_sudo)
    if name in (existing or "").splitlines():
        if not owns_volume():
            raise ValueError(
                f"Volume {name} already contains independently managed state."
            )
        state = volume_helper(
            "sh", "-ec", f"if test -f /state/{_READY}; then echo ready; fi"
        )
        if state == "ready":
            return
        _docker("volume", "rm", name, use_sudo=use_sudo)

    # Docker inherits the OS file position after tar validation.
    with TemporaryFile(buffering=0) as archive:
        if (
            _docker(
                "cp",
                "-a",
                f"{container}:{target}/.",
                "-",
                stdout=archive,
                missing_path_ok=True,
                use_sudo=use_sudo,
            )
            is None
        ):
            return
        archive.seek(0)
        _validate_tar(archive)
        archive.seek(0)
        options = [
            arg
            for label, value in labels.items()
            for arg in ("--label", f"{label}={value}")
        ]
        _docker("volume", "create", *options, name, use_sudo=use_sudo)
        if not owns_volume():
            raise ValueError(f"Volume {name} was created by another operation.")
        try:
            volume_helper(
                "sh",
                "-ec",
                f"tar -C /state --numeric-owner -xpf - && touch /state/{_READY}",
                stdin=archive,
            )
        except (ValueError, OSError, subprocess.SubprocessError):
            try:
                _docker("volume", "rm", name, use_sudo=use_sudo)
            except (ValueError, OSError, subprocess.SubprocessError):
                logger.warning("Could not remove incomplete migration volume %s", name)
            raise
        logger.info("Preserved legacy provider state in %s", name)


def _resume(stopped: list[str], use_sudo: bool) -> None:
    for container in stopped:
        try:
            _docker("start", container, use_sudo=use_sudo)
        except (ValueError, OSError, subprocess.SubprocessError):
            logger.warning("Could not restart the legacy container %s", container)


def preserve_legacy_app_state(
    project: str,
    directory: Path,
    *,
    use_sudo: bool = False,
    stop_running: bool = True,
    stopped_only: bool = False,
) -> list[str]:
    """Copy legacy state before a managed deployment can remove its container."""
    stopped = []
    try:
        sources = list(_legacy_containers(project, directory, use_sudo=use_sudo))
        for container, status, target, key in sources:
            if stopped_only and status in {"running", "paused", "restarting"}:
                continue
            if status == "running" and stop_running:
                _docker("stop", container, use_sudo=use_sudo)
                stopped.append(container)
            elif status not in {"created", "exited"}:
                raise ValueError(f"Stop the legacy container before saving {key}.")
            _snapshot(project, container, target, key, use_sudo=use_sudo)
    except BaseException:
        _resume(stopped, use_sudo)
        raise
    return stopped


def run_with_state(
    project: str | None,
    directory: Path,
    run: Callable[..., int],
    command: list[str],
    use_sudo: bool,
) -> int:
    stopped = (
        preserve_legacy_app_state(project, directory, use_sudo=use_sudo)
        if project
        else []
    )
    result = 1
    try:
        result = run(command, use_sudo=use_sudo)
        return result
    finally:
        if result:
            _resume(stopped, use_sudo)
