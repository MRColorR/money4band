"""Stack management API - start / stop the Docker Compose stack."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from money4band.api._deps import ConfigPaths, get_paths
from money4band.api.schemas import StatusMessage
from money4band.docker.preflight import (
    ProxyPolicyError,
    check_config_proxy_policy,
    check_saved_stacks,
    load_deployment_catalog,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/stack", tags=["stack"])


def _check_planned_start(paths: ConfigPaths) -> tuple[dict, tuple[str, ...]]:
    from money4band.core.loader import load_json_config
    from money4band.docker.helper import get_active_profiles

    catalog = load_deployment_catalog(
        paths.app_config or paths.m4b_config, paths.user_config, offline=False
    )
    user = load_json_config(paths.user_config, read_only=True)
    check_config_proxy_policy(catalog, user, instance="main stack")
    profiles = tuple(get_active_profiles(user, catalog))
    check_saved_stacks(catalog, main_compose=None, profiles=profiles)
    return catalog, profiles


def _regenerate_stack_files(paths: ConfigPaths, app_config: dict) -> None:
    """Rebuild docker-compose.yaml and .env from the current config.

    The API mutates config without regenerating the artifacts, and a
    successful start wipes .env, so regenerate before every start.
    Idempotent: identical config yields identical files.
    """
    from money4band.docker.generator import (
        assemble_docker_compose,
        generate_env_file,
    )

    assemble_docker_compose(
        m4b_config_path_or_dict=paths.m4b_config,
        app_config_path_or_dict=app_config,
        user_config_path_or_dict=paths.user_config,
        compose_output_path="./docker-compose.yaml",
        is_main_instance=True,
    )
    generate_env_file(
        m4b_config_path_or_dict=paths.m4b_config,
        app_config_path_or_dict=app_config,
        user_config_path_or_dict=paths.user_config,
        env_output_path="./.env",
        is_main_instance=True,
    )


@router.post("/start", response_model=StatusMessage)
async def start_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    """Start all Docker Compose stacks (main + proxy instances)."""
    from money4band.docker.start import start_all_stacks

    try:
        catalog, profiles = await asyncio.to_thread(_check_planned_start, paths)
        await asyncio.to_thread(_regenerate_stack_files, paths, catalog)
        started = await asyncio.to_thread(
            start_all_stacks,
            skip_questions=True,
            profiles=profiles,
            policy_catalog=catalog,
        )
        if not started:
            raise HTTPException(
                status_code=500, detail="Stack failed to start - check the logs"
            )
        return {"status": "ok", "message": "Stack started"}
    except ProxyPolicyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to start stack")
        raise HTTPException(
            status_code=500, detail=str(exc) or type(exc).__name__
        ) from exc


@router.post("/stop", response_model=StatusMessage)
async def stop_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    """Stop all Docker Compose stacks (main + proxy instances)."""
    from money4band.docker.stop import stop_all_stacks

    try:
        stopped = await asyncio.to_thread(stop_all_stacks, skip_questions=True)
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
            status_code=500, detail=str(exc) or type(exc).__name__
        ) from exc


@router.post("/restart", response_model=StatusMessage)
async def restart_stack(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    """Stop then start all stacks."""
    from money4band.docker.start import start_all_stacks
    from money4band.docker.stop import stop_all_stacks

    try:
        catalog, profiles = await asyncio.to_thread(_check_planned_start, paths)
        await asyncio.to_thread(stop_all_stacks, skip_questions=True)
        await asyncio.to_thread(_regenerate_stack_files, paths, catalog)
        started = await asyncio.to_thread(
            start_all_stacks,
            skip_questions=True,
            profiles=profiles,
            policy_catalog=catalog,
        )
        if not started:
            raise HTTPException(
                status_code=500, detail="Stack failed to restart - check the logs"
            )
        return {"status": "ok", "message": "Stack restarted"}
    except ProxyPolicyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to restart stack")
        raise HTTPException(
            status_code=500, detail=str(exc) or type(exc).__name__
        ) from exc
