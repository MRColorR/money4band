"""Stack management API - start / stop the Docker Compose stack."""

from __future__ import annotations

import logging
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


def _active_profiles() -> tuple[str, ...]:
    """Resolve the compose profiles for the current config.

    Every generated service is profile-gated, so starting without the
    resolved profile set would start nothing at all.
    """
    from money4band.api._deps import load_app_config, load_user_config
    from money4band.docker.helper import get_active_profiles

    return tuple(get_active_profiles(load_user_config(), load_app_config()))


def _regenerate_stack_files(paths: ConfigPaths) -> list[str]:
    """Rebuild docker-compose.yaml and .env from the current config.

    The API mutates config without regenerating the artifacts, and a
    successful start wipes .env, so regenerate before every start.
    Idempotent: identical config yields identical files.
    """
    from money4band.core.dumper import write_json
    from money4band.core.loader import (
        load_app_config_with_overlays,
        load_json_config,
        retired_app_warnings,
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
    return retired_app_warnings(app_config, user_config) + [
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
    }


def _start_args(paths: ConfigPaths) -> dict[str, Any]:
    from money4band.core.loader import load_json_config

    config = load_json_config(paths.user_config)
    return {
        **_stack_args(paths),
        "main_env_file": str(Path(paths.base_dir) / ".env"),
        "profiles": _active_profiles(),
        "instance_projects": config.get("proxies", {}).get("instance_projects"),
    }


@router.post("/start", response_model=StackStatus)
def start_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    """Start all Docker Compose stacks (main + proxy instances)."""
    from money4band.docker.start import start_all_stacks

    try:
        with config_write_lock:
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
        with config_write_lock:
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
        with config_write_lock:
            warnings = _regenerate_stack_files(paths)
            stopped = stop_all_stacks(**_stack_args(paths))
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
