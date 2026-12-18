"""Preview and save local setup imports without returning private values."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from money4band.api._config_lock import config_write_lock
from money4band.api._deps import ConfigPaths, get_paths, initial_setup_config
from money4band.apps.setup_import import (
    IMPORT_FORMATS,
    MAX_IMPORT_CHARS,
    SetupImportError,
    SetupImportPlan,
    apply_setup_import,
    preview_setup_import,
)
from money4band.network.proxy_policy import ProxyPolicyError

router = APIRouter(prefix="/api/import", tags=["import"])
_MAX_REQUEST_BYTES = 12 * MAX_IMPORT_CHARS + 512


class ImportPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: str = Field(max_length=32)
    content: str = Field(max_length=MAX_IMPORT_CHARS)


@router.get("/formats")
def import_formats() -> dict[str, list[str]]:
    return {"formats": list(IMPORT_FORMATS)}


async def _payload(request: Request) -> ImportPayload:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413, detail="Import request is too large.")
        body.extend(chunk)
    try:
        return ImportPayload.model_validate(json.loads(body))
    except (ValueError, RecursionError):
        raise HTTPException(status_code=422, detail="Invalid import request.") from None


@router.post("/preview")
async def preview_import(
    request: Request, paths: ConfigPaths = Depends(get_paths)
) -> dict:
    payload = await _payload(request)
    try:
        plan = await run_in_threadpool(
            preview_setup_import,
            payload.source,
            payload.content,
            paths.user_config,
            paths.app_config,
            initial_config=initial_setup_config(paths),
        )
    except SetupImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return plan.preview()


@router.post("/save")
async def save_import(
    request: Request, paths: ConfigPaths = Depends(get_paths)
) -> dict:
    payload = await _payload(request)

    def save() -> SetupImportPlan:
        with config_write_lock(paths.user_config):
            return apply_setup_import(
                payload.source,
                payload.content,
                paths.user_config,
                paths.app_config,
                initial_config=initial_setup_config(paths),
            )

    try:
        plan = await run_in_threadpool(save)
    except SetupImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except ProxyPolicyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return plan.preview()
