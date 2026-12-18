"""Backup & Restore API."""

from __future__ import annotations

import logging
import os
import re
import stat
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from tarfile import TarError
from tempfile import TemporaryDirectory
from typing import IO, Any, Literal
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from money4band.api._config_lock import config_write_lock
from money4band.api._deps import ConfigPaths, get_paths, is_direct_loopback
from money4band.api.schemas import BackupCleanup, BackupEntry, BackupRestore, StatusPath
from money4band.core.backup import get_backup_dir

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/backups", tags=["backups"])
_PORTABLE_NAME = re.compile(r"m4b-portable-\d{8}T\d{6}Z-[0-9a-f]{32}\.zip")
_CHUNK_SIZE = 1024 * 1024


class PortableArchive(BaseModel):
    name: str
    size: int


class PortableArchives(BaseModel):
    archives: list[PortableArchive]


def _require_portable_local(request: Request) -> None:
    if not is_direct_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Portable archives can only be accessed directly from localhost.",
        )


def _linked(meta: os.stat_result) -> bool:
    return stat.S_ISLNK(meta.st_mode) or bool(
        getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _portable_directory(paths: ConfigPaths, *, create: bool = False) -> Path:
    path = Path(paths.base_dir).resolve() / ".backup"
    for folder in (path, path / "portable"):
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)
        try:
            meta = folder.lstat()
        except FileNotFoundError:
            break
        if _linked(meta) or not stat.S_ISDIR(meta.st_mode):
            raise HTTPException(409, "The portable archive directory is unavailable.")
        if folder != path and os.name != "nt" and meta.st_mode & 0o077:
            raise HTTPException(
                409, "The portable archive directory must be private to its owner."
            )
    return path / "portable"


def _archive_stat(path: Path) -> os.stat_result:
    meta = path.lstat()
    if _linked(meta) or not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
        raise FileNotFoundError
    return meta


def _run_archive_operation(
    paths: ConfigPaths, archive: Path, operation: Literal["backup", "restore"]
) -> None:
    from money4band.core.portable import run_portable_operation

    try:
        with config_write_lock(paths.user_config):
            run_portable_operation(
                Path(paths.base_dir),
                Path(paths.m4b_config),
                Path(paths.user_config),
                archive,
                operation=operation,
                dashboard_pid=os.getpid() if operation == "restore" else None,
            )
    except (ValueError, BadZipFile, TarError, KeyError, TypeError, RuntimeError) as exc:
        # Core errors can include local paths, archive contents or Docker output.
        message = str(exc)
        if message == "Deployment files must stay within this Money4Band installation.":
            raise HTTPException(409, message) from None
        if message.startswith(
            "Stop the M4B stack before continuing. Containers still exist"
        ):
            raise HTTPException(
                409, "Remove the existing stack containers before restoring."
            ) from None
        if message.startswith("Stop the M4B stack before continuing."):
            raise HTTPException(409, "Stop the M4B stack before continuing.") from None
        if message.startswith("Restore requires a fresh installation"):
            raise HTTPException(
                409, "Restore requires a fresh installation without saved state."
            ) from None
        if message.startswith("Run setup before exporting"):
            raise HTTPException(409, "Run setup before creating an archive.") from None
        if message.startswith("Portable backups currently use the standard"):
            raise HTTPException(
                409,
                "Portable archives require the standard M4B configuration directory and filenames.",
            ) from None
        if message.startswith("Unset M4B_DATA_DIR before restoring"):
            raise HTTPException(
                409,
                "Unset M4B_DATA_DIR before restoring to the installation's .m4b directory.",
            ) from None
        if message.startswith("Docker volume ") and "already exists" in message:
            raise HTTPException(
                409, "An archive volume conflicts with Docker state on this machine."
            ) from None
        if message.startswith("Docker ") and " failed:" in message:
            raise HTTPException(
                503, "Docker could not complete the archive operation."
            ) from None
        if operation == "restore":
            raise HTTPException(
                400, "The portable archive could not be restored."
            ) from None
        raise HTTPException(409, "This installation could not be archived.") from None
    except OSError:
        raise HTTPException(
            503, "Check that Docker and local storage are available."
        ) from None


@router.get(
    "/portable",
    response_model=PortableArchives,
    dependencies=[Depends(_require_portable_local)],
)
def list_portable_archives(paths: ConfigPaths = Depends(get_paths)) -> PortableArchives:
    """List the archives created by this installation's dashboard."""
    archives = []
    try:
        directory = _portable_directory(paths)
        for path in sorted(directory.iterdir(), reverse=True):
            if not _PORTABLE_NAME.fullmatch(path.name):
                continue
            try:
                size = _archive_stat(path).st_size
            except FileNotFoundError:
                continue
            archives.append(PortableArchive(name=path.name, size=size))
    except FileNotFoundError:
        pass
    except OSError:
        raise HTTPException(
            503, "The portable archive directory is unavailable."
        ) from None
    return PortableArchives(archives=archives)


@router.post(
    "/portable",
    response_model=PortableArchive,
    dependencies=[Depends(_require_portable_local)],
)
def create_portable_archive(paths: ConfigPaths = Depends(get_paths)) -> PortableArchive:
    """Create an archive of a stopped installation."""
    name = f"m4b-portable-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex}.zip"
    try:
        directory = _portable_directory(paths, create=True)
        with TemporaryDirectory(prefix=".pending-", dir=directory) as scratch:
            staging = Path(scratch) / name
            _run_archive_operation(paths, staging, "backup")
            size = _archive_stat(staging).st_size
            if os.name != "nt":
                staging.chmod(0o600)
            staging.replace(directory / name)
    except OSError:
        raise HTTPException(503, "The portable archive could not be saved.") from None
    return PortableArchive(name=name, size=size)


def _open_portable_archive(
    name: str, paths: ConfigPaths = Depends(get_paths)
) -> Iterator[IO[bytes]]:
    if not _PORTABLE_NAME.fullmatch(name):
        raise HTTPException(404, "Portable archive not found.")
    try:
        path = _portable_directory(paths) / name
        expected = _archive_stat(path)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise HTTPException(404, "Portable archive not found.") from None
    except OSError:
        raise HTTPException(503, "The portable archive could not be opened.") from None
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(opened, expected) or opened.st_nlink != 1:
            raise HTTPException(404, "Portable archive not found.")
        yield stream


@router.get(
    "/portable/{name}",
    dependencies=[Depends(_require_portable_local)],
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
def download_portable_archive(
    name: str, stream: IO[bytes] = Depends(_open_portable_archive)
) -> StreamingResponse:
    """Download a dashboard-created archive as a ZIP attachment."""
    return StreamingResponse(
        iter(lambda: stream.read(_CHUNK_SIZE), b""),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Content-Length": str(os.fstat(stream.fileno()).st_size),
        },
    )


@router.post(
    "/portable/restore",
    dependencies=[Depends(_require_portable_local)],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def restore_portable_archive(
    request: Request,
    paths: ConfigPaths = Depends(get_paths),
) -> dict[str, str]:
    """Restore a portable ZIP into a fresh installation."""
    content_type = (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if content_type != "application/zip":
        raise HTTPException(415, "Send the portable archive as application/zip.")
    try:
        with TemporaryDirectory(prefix="m4b-restore-") as scratch:
            archive = Path(scratch) / "upload.zip"
            with archive.open("xb") as upload:
                async for chunk in request.stream():
                    if chunk:
                        await run_in_threadpool(upload.write, chunk)
                if upload.tell() == 0:
                    raise HTTPException(400, "The portable archive is empty.")
            await run_in_threadpool(_run_archive_operation, paths, archive, "restore")
    except ClientDisconnect:
        raise HTTPException(400, "The archive upload was interrupted.") from None
    except OSError:
        raise HTTPException(503, "The uploaded archive could not be saved.") from None
    return {"status": "ok"}


@router.get("", response_model=list[BackupEntry])
async def list_all_backups(
    paths: ConfigPaths = Depends(get_paths),
) -> list[dict[str, Any]]:
    """List available config backups, newest first."""
    from money4band.core.backup import list_backups

    backups = list_backups()
    return [
        {
            "path": str(b.path),
            "timestamp": b.timestamp,
            "size": Path(b.path).stat().st_size if Path(b.path).exists() else 0,
        }
        for b in backups
    ]


@router.post("", response_model=StatusPath)
def create_new_backup(
    paths: ConfigPaths = Depends(get_paths),
) -> dict[str, str]:
    """Create a new backup of the current config."""
    from money4band.core.backup import create_backup

    with config_write_lock(paths.user_config):
        backup_path = create_backup(paths.user_config)
    return {"status": "ok", "path": str(backup_path)}


class RestoreRequest(BaseModel):
    """Identify which backup to restore."""

    path: str


@router.post("/restore", response_model=BackupRestore)
def restore_from_backup(
    payload: RestoreRequest,
    paths: ConfigPaths = Depends(get_paths),
) -> dict[str, str]:
    """Restore a previously created backup."""
    from money4band.core.backup import restore_backup

    # Resolve at request time: freezing the backup dir at import broke
    # restores after a data-dir migration (validated against a stale dir).
    with config_write_lock(paths.user_config):
        resolved = Path(payload.path).resolve()
        if not resolved.is_relative_to(get_backup_dir().resolve()):
            raise HTTPException(
                status_code=400, detail="Path must be inside the backup directory"
            )
        if not resolved.is_file():
            raise HTTPException(status_code=404, detail="Backup file not found")
        restore_backup(str(resolved), paths.user_config)
    return {"status": "ok", "restored_from": str(resolved)}


@router.delete("/cleanup", response_model=BackupCleanup)
def cleanup_old_backups(
    keep: int = Query(5, ge=1, description="Number of recent backups to keep"),
    paths: ConfigPaths = Depends(get_paths),
) -> dict[str, Any]:
    """Delete old backups, keeping the *keep* most recent."""
    from money4band.core.backup import cleanup_backups

    with config_write_lock(paths.user_config):
        deleted = cleanup_backups(keep=keep)
    return {"status": "ok", "deleted_count": deleted}
