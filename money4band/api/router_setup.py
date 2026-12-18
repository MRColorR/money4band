"""Local setup preview and save endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from money4band.api._config_lock import config_write_lock
from money4band.api._deps import ConfigPaths, get_paths, initial_setup_config
from money4band.apps.setup_plan import SetupEdit, require_setup_credentials, setup_plan
from money4band.core.backup import create_backup
from money4band.core.dumper import write_json
from money4band.core.loader import load_app_config_with_overlays, load_json_config
from money4band.network.proxy_policy import (
    ProxyPolicyError,
    proxy_plan,
    require_proxy_app,
)

router = APIRouter(prefix="/api/setup", tags=["setup"])


def _setup(
    paths: ConfigPaths, edit: SetupEdit, *, save: bool = False
) -> dict[str, Any]:
    catalog = load_app_config_with_overlays(
        paths.m4b_config, user_config_path=paths.user_config
    )
    seed = initial_setup_config(paths)
    saved = load_json_config(paths.user_config) if seed is None else seed
    config, preview = setup_plan(saved, catalog, edit)
    if save:
        require_setup_credentials(edit, preview)
        require_proxy_app(proxy_plan(catalog, config))
        from money4band.system.detector import calculate_resource_limits

        if not config.get("resource_limits"):
            calculate_resource_limits(
                config, m4b_config=load_json_config(paths.m4b_config)
            )
        config.setdefault("settings", {})["setup_completed"] = True
        if seed is None:
            create_backup(paths.user_config)
        write_json(config, paths.user_config, encrypt=True)
    return preview


@router.get("")
def get_setup(paths: ConfigPaths = Depends(get_paths)) -> dict[str, Any]:
    return _setup(paths, SetupEdit())


async def _edit(request: Request) -> SetupEdit:
    try:
        return SetupEdit.model_validate(await request.json())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid setup request.") from exc


@router.post("/preview")
async def preview_setup(
    request: Request, paths: ConfigPaths = Depends(get_paths)
) -> dict[str, Any]:
    edit = await _edit(request)
    try:
        return _setup(paths, edit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/save")
async def save_setup(
    request: Request, paths: ConfigPaths = Depends(get_paths)
) -> dict[str, Any]:
    import asyncio

    edit = await _edit(request)

    def save() -> dict[str, Any]:
        with config_write_lock(paths.user_config):
            return _setup(paths, edit, save=True)

    try:
        return await asyncio.to_thread(save)
    except ProxyPolicyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
