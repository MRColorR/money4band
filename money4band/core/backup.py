from __future__ import annotations

"""Config backup and restore utilities.

Backups live as copies of the (possibly encrypted) user-config file under
``<m4b_data_dir>/backups/`` (resolved by ``money4band.core.paths``) with
ISO-8601 timestamps in the filename. The module intentionally copies the
*raw file bytes* so encrypted configs stay encrypted and plaintext configs
stay plaintext - no re-encryption needed.
"""

import logging
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from money4band.core.paths import get_m4b_data_dir

logger = logging.getLogger(__name__)

DEFAULT_KEEP = 5
_BACKUP_TIMESTAMP = "%Y%m%dT%H%M%SZ"
_PRECISE_BACKUP_TIMESTAMP = "%Y%m%dT%H%M%S.%fZ"


class BackupInfo(NamedTuple):
    path: Path
    timestamp: datetime


def get_backup_dir() -> Path:
    """Return the backup directory, lazily resolving the M4B data dir."""
    return get_m4b_data_dir() / "backups"


def _backup_dir() -> Path:
    """Return (and lazily create) the backup directory."""
    bdir = get_backup_dir()
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def create_backup(config_path: str) -> Path:
    """Copy *config_path* into the backup directory with a timestamp suffix.

    Returns the ``Path`` of the newly created backup file.
    """
    src = Path(config_path)
    if not src.is_file():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    now = datetime.now(tz=timezone.utc)
    ts = now.strftime(_BACKUP_TIMESTAMP)
    folder = _backup_dir()
    while True:
        dest = folder / f"user-config.{ts}.bak"
        try:
            fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            now += timedelta(microseconds=1)
            ts = now.strftime(_PRECISE_BACKUP_TIMESTAMP)
        else:
            break
    try:
        with os.fdopen(fd, "wb") as target, src.open("rb") as source:
            shutil.copyfileobj(source, target)
        shutil.copystat(src, dest)
    except OSError:
        dest.unlink(missing_ok=True)
        raise
    logger.info("Backup created: %s", dest)
    return dest


def list_backups() -> list[BackupInfo]:
    """Return all backups sorted newest-first."""
    result: list[BackupInfo] = []
    bdir = _backup_dir()
    for p in bdir.glob("user-config.*.bak"):
        ts_str = p.stem.removeprefix("user-config.")
        timestamp_format = (
            _PRECISE_BACKUP_TIMESTAMP if "." in ts_str else _BACKUP_TIMESTAMP
        )
        try:
            ts = datetime.strptime(ts_str, timestamp_format).replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            logger.warning("Skipping unrecognised backup file: %s", p.name)
            continue
        result.append(BackupInfo(path=p, timestamp=ts))
    result.sort(key=lambda b: b.timestamp, reverse=True)
    return result


def restore_backup(backup_path: str | Path, config_path: str) -> None:
    """Restore a backup file over the live config."""
    src = Path(backup_path)
    if not src.is_file():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")
    target = Path(config_path).resolve()
    fd, temp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        shutil.copy2(src, temp_path)
        temp_path.replace(target)
    finally:
        temp_path.unlink(missing_ok=True)
    logger.info("Restored backup %s -> %s", src.name, config_path)


def cleanup_backups(keep: int = DEFAULT_KEEP) -> int:
    """Delete old backups, keeping the *keep* most recent ones.

    Returns the number of files deleted.
    """
    backups = list_backups()
    to_delete = backups[keep:]
    for b in to_delete:
        b.path.unlink()
        logger.info("Deleted old backup: %s", b.path.name)
    return len(to_delete)
