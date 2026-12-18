"""Move a stopped M4B installation, including its Docker-managed state."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import IO, Literal
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from cryptography.fernet import Fernet, InvalidToken

from money4band.core.crypto import MAGIC_PREFIX

_PROJECT = "com.docker.compose.project"
_VOLUME = "com.docker.compose.volume"
_RESTORE = "org.money4band.portable-restore"
_HELPER = "docker.io/library/busybox@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec"
_ROOTS = (
    "config",
    ".data",
    "m4b_proxy_instances",
    "proxies.txt",
    "docker-compose.yaml",
    ".env.meta",
)
_RUNTIME = ("master.key", "session.salt", "backups")
_CONFIG_TRANSIENT = {
    ".dashboard.pid",
    ".dashboard.owner",
}


def _docker(*args, stdin=None, stdout=None) -> str:
    result = subprocess.run(
        ["docker", *args],
        stdin=stdin,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        raise ValueError(f"Docker {args[0]} failed: {detail or result.returncode}")
    return (result.stdout or b"").decode().strip()


def _projects(base: Path) -> list[str]:
    from money4band.docker.helper import (
        local_proxy_directories,
        require_local_deployment_path,
    )

    base = base.resolve()
    main_config = base / "config/m4b-config.json"
    require_local_deployment_path(main_config)
    require_local_deployment_path(base / "config/user-config.json")
    configs = [main_config]
    configs.extend(
        config
        for directory in local_proxy_directories(
            base / "m4b_proxy_instances", reject_unsafe=True
        )
        if (config := directory / "m4b-config.json").is_file()
    )
    names = []
    for path in configs:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        name = config.get("project", {}).get("compose_project_name", "money4band")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
            raise ValueError("Invalid Compose project name in installation.")
        if path != configs[0] and name != path.parent.name:
            raise ValueError(
                "A proxy instance directory does not match its project name."
            )
        if name in names:
            raise ValueError("Duplicate Compose project name in installation.")
        names.append(name)
    return names


def _assert_stopped(projects: list[str]) -> None:
    for project in projects:
        if _docker("ps", "-aq", "--filter", f"label={_PROJECT}={project}"):
            raise ValueError(
                f"Stop the M4B stack before continuing. Containers still exist for {project}."
            )


def _assert_quiescent(projects: list[str]) -> None:
    for project in projects:
        if _docker("ps", "-q", "--filter", f"label={_PROJECT}={project}"):
            raise ValueError(
                f"Stop the M4B stack before continuing. {project} is running."
            )


def _inspect_volume(name: str) -> dict:
    volume: dict = json.loads(
        _docker("volume", "inspect", "--format", "{{json .}}", name)
    )
    return volume


def _volumes(projects: list[str]) -> list[dict[str, str]]:
    volumes = []
    for project in projects:
        names = _docker("volume", "ls", "-q", "--filter", f"label={_PROJECT}={project}")
        for name in sorted(names.splitlines()):
            info = _inspect_volume(name)
            labels = info.get("Labels") or {}
            key = labels.get(_VOLUME, "")
            if (
                labels.get(_PROJECT) != project
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", key)
                or name != f"{project}_{key}"
                or info.get("Driver") != "local"
                or info.get("Options")
            ):
                raise ValueError(
                    f"Volume {name} has a nonstandard driver or ownership. Back it up separately."
                )
            volumes.append({"name": name, "project": project, "key": key})
    return volumes


def _safe_path(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (
        not path.parts
        or path.is_absolute()
        or path.as_posix() != name.rstrip("/")
        or any(
            part == ".."
            or part.endswith((".", " "))
            or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
            or re.fullmatch(r"(?i)(?:con|nul|prn|aux|com[0-9]|lpt[0-9])(?:\..*)?", part)
            for part in path.parts
        )
    ):
        raise ValueError("Unsafe path in portable installation archive.")
    return path


def _is_link(path: Path) -> bool:
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(meta.st_mode) or bool(
        getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _is_generated(parts: tuple[str, ...]) -> bool:
    if parts == (".env",):
        return True
    if parts[0] == "m4b_proxy_instances" and len(parts) == 3:
        return parts[-1] == ".env" or parts[-1].endswith(".m4b-lock")
    return (
        parts[0] == "config"
        and len(parts) == 2
        and (
            parts[-1] in _CONFIG_TRANSIENT
            or parts[-1].endswith((".m4b-lock", ".setup_progress.json", ".tmp"))
        )
    )


def _add_path(archive: ZipFile, path: Path, entry: str, excluded: Path) -> None:
    if path == excluded or _is_generated(PurePosixPath(entry).parts[1:]):
        return
    meta = path.lstat()
    if _is_link(path):
        raise ValueError(
            f"Cannot include linked path in a portable installation: {path}"
        )
    _safe_path(entry)
    if stat.S_ISDIR(meta.st_mode):
        archive.write(path, entry)
        for child in sorted(path.iterdir()):
            _add_path(archive, child, f"{entry}/{child.name}", excluded)
    elif stat.S_ISREG(meta.st_mode):
        archive.write(path, entry)
    else:
        raise ValueError(
            f"Cannot include special file in a portable installation: {path}"
        )


def _check_encryption(base: Path, key: Path) -> None:
    prefix = MAGIC_PREFIX.encode("ascii")
    configs = [base / "config/user-config.json"]
    configs.extend(sorted(base.glob("m4b_proxy_instances/*/user-config.json")))
    for config in configs:
        contents = config.read_bytes()
        if not contents.startswith(prefix):
            continue
        if not key.is_file():
            raise ValueError("The encryption master key is missing.")
        try:
            Fernet(key.read_bytes().strip()).decrypt(contents[len(prefix) :])
        except (InvalidToken, ValueError) as exc:
            raise ValueError(
                f"The encryption master key cannot unlock {config.relative_to(base)}."
            ) from exc


def run_portable_operation(
    base: Path,
    project_config: Path,
    user_config: Path,
    archive: Path,
    *,
    operation: Literal["backup", "restore"],
    dashboard_pid: int | None = None,
) -> None:
    """Apply the same paths and locking rules for CLI, menu and API."""
    from money4band.core.mutation import installation_mutation
    from money4band.core.paths import get_m4b_data_dir

    base = base.resolve()
    if (project_config.resolve(), user_config.resolve()) != (
        base / "config/m4b-config.json",
        base / "config/user-config.json",
    ):
        raise ValueError(
            "Portable backups currently use the standard M4B config directory and filenames."
        )
    archive = archive.expanduser().resolve()
    with installation_mutation(user_config):
        if operation == "backup":
            export_installation(base, get_m4b_data_dir(), archive)
            return
        custom_runtime = os.environ.get("M4B_DATA_DIR")
        if (
            custom_runtime
            and Path(custom_runtime).expanduser().resolve() != base / ".m4b"
        ):
            raise ValueError(
                "Unset M4B_DATA_DIR before restoring into the installation's .m4b directory."
            )
        restore_installation(base, archive, dashboard_pid=dashboard_pid)


def export_installation(base: Path, runtime: Path, destination: Path) -> None:
    """Write all managed installation state to a fresh archive."""
    base = base.resolve()
    destination = destination.resolve()
    if not (base / "config/user-config.json").is_file():
        raise ValueError("Run setup before exporting this installation.")
    projects = _projects(base)
    _check_encryption(base, runtime / "master.key")
    _assert_quiescent(projects)
    from money4band.docker.app_state import preserve_legacy_app_state
    from money4band.docker.helper import compose_project_conflicts

    for index, project in enumerate(projects):
        directory = base / "m4b_proxy_instances" / project if index else base
        if compose_project_conflicts(project, str(directory)):
            raise ValueError(
                f"Docker project {project} belongs to another installation."
            )
        preserve_legacy_app_state(project, directory, stop_running=False)
    volumes = _volumes(projects)
    with open(
        destination, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)
    ) as output:
        try:
            with (
                ZipFile(output, "w", ZIP_DEFLATED) as archive,
                TemporaryDirectory() as scratch,
            ):
                for root in _ROOTS:
                    path = base / root
                    if path.exists() or path.is_symlink():
                        _add_path(archive, path, f"files/{root}", destination)
                for root in _RUNTIME:
                    path = runtime / root
                    if path.exists() or path.is_symlink():
                        _add_path(archive, path, f"files/.m4b/{root}", destination)
                for volume in volumes:
                    tar = Path(scratch) / "volume.tar"
                    with tar.open("w+b") as output_tar:
                        _docker(
                            "run",
                            "--rm",
                            "--network",
                            "none",
                            "--read-only",
                            "--mount",
                            f"type=volume,source={volume['name']},target=/state,readonly",
                            _HELPER,
                            "tar",
                            "-C",
                            "/state",
                            "-cf",
                            "-",
                            ".",
                            stdout=output_tar,
                        )
                    _validate_tar(tar)
                    archive.write(tar, f"volumes/{volume['name']}.tar")
                _assert_quiescent(projects)
                archive.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "version": 1,
                            "projects": projects,
                            "volumes": volumes,
                        }
                    ),
                )
        except BaseException:
            output.close()
            destination.unlink()
            raise


def _validate_tar(path: Path | IO[bytes]) -> None:
    stream = (
        tarfile.open(path, "r:")
        if isinstance(path, Path)
        else tarfile.open(fileobj=path, mode="r:")
    )
    with stream as archive:
        for member in archive:
            # Validate before passing the archive to a privileged filesystem writer.
            if not (member.isdir() or member.isreg()):
                raise ValueError(
                    "Portable Docker volume contains a link or special file."
                )
            name = member.name.removeprefix("./")
            if name not in ("", "."):
                _safe_path(name)


def _extract_files(archive: ZipFile, staging: Path) -> None:
    names = set()
    directory_modes = []
    for member in archive.infolist():
        path = _safe_path(member.filename)
        folded = path.as_posix().casefold()
        if folded in names:
            raise ValueError("Unsafe duplicate path in portable installation archive.")
        names.add(folded)
        mode = member.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ValueError("Unsafe link in portable installation archive.")
        if path.parts[0] == "files":
            relative = path.parts[1:]
            if not relative or relative[0] not in (*_ROOTS, ".m4b"):
                raise ValueError("Unsafe installation path in archive.")
            if relative[0] == ".m4b" and (
                len(relative) < 2 or relative[1] not in _RUNTIME
            ):
                raise ValueError("Unsafe runtime path in archive.")
            if _is_generated(relative):
                raise ValueError("Unexpected generated credential file in archive.")
        elif path.as_posix() == "manifest.json":
            continue
        elif (
            len(path.parts) != 2 or path.parts[0] != "volumes" or path.suffix != ".tar"
        ):
            raise ValueError("Unknown entry in portable installation archive.")
        destination = staging.joinpath(*path.parts)
        bind_data = path.parts[:2] == ("files", ".data") or (
            path.parts[:2] == ("files", "m4b_proxy_instances")
            and path.parts[3:4] == (".data",)
        )
        preserve_mode = bind_data and member.create_system == 3 and mode
        if member.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
            if os.name != "nt" and preserve_mode:
                directory_modes.append((destination, mode & 0o777))
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member) as source, destination.open("xb") as output:
            shutil.copyfileobj(source, output)
        if os.name != "nt":
            destination.chmod(mode & 0o777 if preserve_mode else 0o600)
    for destination, mode in sorted(
        directory_modes, key=lambda entry: len(entry[0].parts), reverse=True
    ):
        destination.chmod(mode)


def _is_own_dashboard_marker(path: Path, pid: int | None) -> bool:
    if pid != os.getpid() or _is_link(path):
        return False
    try:
        recorded = int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    # A frozen background server is launched through the PyInstaller parent.
    return recorded == pid or (
        getattr(sys, "frozen", False) and recorded == os.getppid()
    )


def restore_installation(
    base: Path, source: Path, *, dashboard_pid: int | None = None
) -> None:
    """Restore into a fresh installation without overwriting existing state."""
    runtime = base / ".m4b"
    occupied = [base / "config/user-config.json", base / ".env"]
    pid_file = base / "config/.dashboard.pid"
    if not _is_own_dashboard_marker(pid_file, dashboard_pid):
        occupied.append(pid_file)
    occupied += [base / name for name in _ROOTS if name != "config"]
    occupied += [runtime / name for name in _RUNTIME]
    if any(path.exists() or _is_link(path) for path in occupied):
        raise ValueError("Restore requires a fresh installation without saved state.")
    if _is_link(base / "config") or _is_link(runtime):
        raise ValueError(
            "Restore cannot target a linked configuration or data directory."
        )
    with TemporaryDirectory(prefix=".m4b-portable-", dir=base) as scratch:
        staging = Path(scratch)
        with ZipFile(source) as archive:
            _extract_files(archive, staging)
            manifest = json.loads(archive.read("manifest.json"))
        files = staging / "files"
        projects = _projects(files)
        if (
            not isinstance(manifest, dict)
            or manifest.get("version") != 1
            or manifest.get("projects") != projects
            or not isinstance(manifest.get("volumes"), list)
        ):
            raise ValueError(
                "Unsupported or inconsistent portable installation archive."
            )
        if not (files / "config/user-config.json").is_file():
            raise ValueError("The archive is missing the user configuration.")
        _check_encryption(files, files / ".m4b/master.key")
        existing = set(_docker("volume", "ls", "-q").splitlines())
        tars = {}
        for entry in manifest["volumes"]:
            project, key, name = (entry[field] for field in ("project", "key", "name"))
            if project not in projects or not re.fullmatch(
                r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", key
            ):
                raise ValueError("Invalid Docker volume ownership in archive.")
            if name != f"{project}_{key}" or name in tars or name in existing:
                raise ValueError(
                    f"Docker volume {name} already exists or is inconsistent."
                )
            tar = staging / "volumes" / f"{name}.tar"
            _validate_tar(tar)
            tars[name] = (project, key, tar)
        if set((staging / "volumes").glob("*.tar")) != {
            entry[2] for entry in tars.values()
        }:
            raise ValueError("The archive contains unlisted Docker volume data.")
        _assert_stopped(projects)
        _restore_state(base, staging, projects, tars)


def _prepare_volume_parent(directory: Path, key: str) -> None:
    """Allow a non-root process to traverse its restored parent bind."""
    if os.name == "nt":
        return
    from money4band.docker.app_state import APP_STATE, PARENT_BINDS

    for service, (source, mount) in PARENT_BINDS.items():
        _, target, volume = APP_STATE[service]
        if key != volume or not target.startswith(mount + "/"):
            continue
        parent = directory / source
        if parent.is_dir():
            mode = stat.S_IMODE(parent.stat().st_mode)
            if mode & 0o111 != 0o111:
                parent.chmod(mode | 0o111)


def _restore_state(base: Path, staging: Path, projects: list[str], tars: dict) -> None:
    token = uuid4().hex
    created = []
    published = []
    files = staging / "files"
    try:
        for path in sorted((files / "config").rglob("*")):
            target = base / path.relative_to(files)
            if _is_link(target):
                raise ValueError(f"Restore cannot replace a linked path: {target}")
            if path.is_file() and target.is_dir():
                raise ValueError(f"Restore target is a directory: {target}")
        for name, (project, key, tar) in tars.items():
            directory = (
                files
                if project == projects[0]
                else files / "m4b_proxy_instances" / project
            )
            _prepare_volume_parent(directory, key)
            _docker(
                "volume",
                "create",
                "--label",
                f"{_PROJECT}={project}",
                "--label",
                f"{_VOLUME}={key}",
                "--label",
                f"{_RESTORE}={token}",
                name,
            )
            if (_inspect_volume(name).get("Labels") or {}).get(_RESTORE) != token:
                raise ValueError(f"Volume {name} was created by another operation.")
            created.append(name)
            with tar.open("rb") as source:
                _docker(
                    "run",
                    "--rm",
                    "-i",
                    "--network",
                    "none",
                    "--read-only",
                    "--mount",
                    f"type=volume,source={name},target=/state",
                    _HELPER,
                    "tar",
                    "-C",
                    "/state",
                    "--numeric-owner",
                    "-xpf",
                    "-",
                    stdin=source,
                )
        _assert_stopped(projects)
        for path in sorted((files / "config").rglob("*")):
            relative = path.relative_to(files)
            target = base / relative
            if path.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            previous = staging / "previous" / relative if target.exists() else None
            if previous is not None:
                previous.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, previous)
            path.replace(target)
            published.append((target, previous))
        for name in (*_ROOTS, *(f".m4b/{key}" for key in _RUNTIME)):
            if name == "config":
                continue
            path = files / name
            if path.exists():
                target = base / name
                target.parent.mkdir(parents=True, exist_ok=True)
                path.replace(target)
                published.append((target, path))
    except BaseException:
        for target, previous in reversed(published):
            if previous is None:
                target.unlink()
            elif previous.is_file():
                previous.replace(target)
            else:
                target.replace(previous)
        for name in reversed(created):
            if (_inspect_volume(name).get("Labels") or {}).get(_RESTORE) == token:
                _docker("volume", "rm", name)
        raise
