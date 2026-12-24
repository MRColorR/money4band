"""Stack management API - start / stop the Docker Compose stack."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from money4band.api._config_lock import config_write_lock
from money4band.api._deps import ConfigPaths, get_paths
from money4band.api.schemas import StatusMessage
from money4band.network.proxy_policy import ProxyPolicyError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/stack", tags=["stack"])


class StackStatus(StatusMessage):
    warnings: list[str] = Field(default_factory=list)


def _regenerate_stack_files(paths: ConfigPaths) -> list[str]:
    """Rebuild docker-compose.yaml and .env from the current config.

    The API mutates config without regenerating the artifacts, and a
    successful start wipes .env, so regenerate before every start.
    Idempotent: identical config yields identical files.
    """
    from money4band.core.dumper import write_json
    from money4band.core.loader import (
        disabled_archive_warnings,
        load_app_config_with_overlays,
        load_json_config,
    )
    from money4band.docker.stack_files import prepare_stack_files
    from money4band.docker.start import check_saved_proxy_stacks
    from money4band.network.proxy_policy import proxy_plan

    app_config = load_app_config_with_overlays(
        paths.m4b_config, user_config_path=paths.user_config
    )
    user_config = load_json_config(paths.user_config)
    plan = proxy_plan(app_config, user_config)
    original_projects = user_config.get("proxies", {}).get("instance_projects")
    prepare_stack_files(
        load_json_config(paths.m4b_config), app_config, user_config, paths.base_dir
    )
    if user_config.get("proxies", {}).get("instance_projects") != original_projects:
        write_json(user_config, paths.user_config, encrypt=True)
    check_saved_proxy_stacks(
        paths.m4b_config, paths.user_config, base_dir=paths.base_dir
    )
    return disabled_archive_warnings(app_config, user_config) + [
        f"{name}: {item.reason}"
        for name, item in plan.items()
        if item.status != "verified"
    ]


def _stack_args(paths: ConfigPaths) -> dict[str, Any]:
    from money4band.core.loader import load_json_config

    config = load_json_config(paths.m4b_config)
    return {
        "main_compose_file": str(Path(paths.base_dir) / "docker-compose.yaml"),
        "instances_dir": str(Path(paths.base_dir) / "m4b_proxy_instances"),
        "main_instance_name": config.get("project", {}).get(
            "compose_project_name", "money4band"
        ),
        "skip_questions": True,
        "user_config_path": paths.user_config,
    }


def _start_args(paths: ConfigPaths) -> dict[str, Any]:
    from money4band.api._deps import load_app_config
    from money4band.core.loader import load_json_config
    from money4band.docker.helper import get_active_profiles

    config = load_json_config(paths.user_config)
    return {
        **_stack_args(paths),
        "main_env_file": str(Path(paths.base_dir) / ".env"),
        "profiles": tuple(get_active_profiles(config, load_app_config(paths))),
        "instance_projects": config.get("proxies", {}).get("instance_projects"),
    }


def _check_restart_ownership(paths: ConfigPaths, main_project: str) -> None:
    from money4band.docker.helper import (
        UnsafeDeploymentPathError,
        compose_project_conflicts,
        get_compose_project_name,
        is_user_root,
        local_proxy_directories,
    )

    base = Path(paths.base_dir).resolve()
    projects = {(main_project, base)}
    try:
        instances = local_proxy_directories(base / "m4b_proxy_instances")
    except UnsafeDeploymentPathError as exc:
        raise HTTPException(409, str(exc)) from exc
    for directory in (
        base,
        *(path for path in instances if (path / "docker-compose.yaml").is_file()),
    ):
        name = get_compose_project_name(str(directory / ".env"))
        if name:
            projects.add((name, directory))

    use_sudo = sys.platform == "linux" and not is_user_root()
    for project, directory in sorted(projects):
        if compose_project_conflicts(project, str(directory), use_sudo=use_sudo):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Docker project '{project}' belongs to another installation. "
                    "Restart it from the owning installation or choose a unique project name."
                ),
            )


@router.post("/start", response_model=StackStatus)
def start_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    """Start all Docker Compose stacks (main + proxy instances)."""
    from money4band.docker.start import start_all_stacks

    try:
        with config_write_lock(paths.user_config):
            warnings = _regenerate_stack_files(paths)
            started = start_all_stacks(**_start_args(paths))
            if not started:
                raise HTTPException(
                    status_code=500, detail="Stack failed to start - check the logs"
                )
        return {"status": "ok", "message": "Stack started", "warnings": warnings or []}
    except HTTPException:
        raise
    except Exception as exc:
        if isinstance(exc, ProxyPolicyError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        logger.exception("Failed to start stack")
        raise HTTPException(
            status_code=500,
            detail="Could not start the stack. See the Money4Band logs.",
        ) from exc


@router.post("/stop", response_model=StatusMessage)
def stop_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    """Stop all Docker Compose stacks (main + proxy instances)."""
    from money4band.docker.stop import stop_all_stacks

    try:
        with config_write_lock(paths.user_config):
            stopped = stop_all_stacks(**_stack_args(paths))
            if not stopped:
                raise HTTPException(
                    status_code=500, detail="Stack failed to stop - check the logs"
                )
        return {"status": "ok", "message": "Stack stopped"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to stop stack")
        raise HTTPException(
            status_code=500, detail="Could not stop the stack. See the Money4Band logs."
        ) from exc


@router.post("/remove", response_model=StatusMessage)
def remove_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    stop_stack(paths)
    return {
        "status": "ok",
        "message": "Stack containers and networks removed. Volumes were kept.",
    }


@router.post("/restart", response_model=StackStatus)
def restart_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    """Stop then start all stacks."""
    from money4band.docker.start import start_all_stacks
    from money4band.docker.stop import stop_all_stacks

    try:
        with config_write_lock(paths.user_config):
            args = _stack_args(paths)
            _check_restart_ownership(paths, args["main_instance_name"])
            warnings = _regenerate_stack_files(paths)
            stopped = stop_all_stacks(**args)
            if not stopped:
                raise HTTPException(
                    status_code=500, detail="Stack failed to stop - check the logs"
                )
            started = start_all_stacks(**_start_args(paths))
            if not started:
                raise HTTPException(
                    status_code=500, detail="Stack failed to restart - check the logs"
                )
        return {
            "status": "ok",
            "message": "Stack restarted",
            "warnings": warnings or [],
        }
    except HTTPException:
        raise
    except Exception as exc:
        if isinstance(exc, ProxyPolicyError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        logger.exception("Failed to restart stack")
        raise HTTPException(
            status_code=500,
            detail="Could not restart the stack. See the Money4Band logs.",
        ) from exc
