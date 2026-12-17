from __future__ import annotations

"""Setup progress tracker - serializes step completion to allow resuming."""

import logging
import os
from pathlib import Path
from typing import Any

from money4band.core.dumper import write_json
from money4band.core.loader import load_json_config
from money4band.core.paths import install_dir

logger = logging.getLogger(__name__)
# Resume marker, under the install root's config dir.
PROGRESS_FILE = os.path.join(str(install_dir()), "config", ".setup_progress.json")


def _progress_path(user_config_path: str | Path | None) -> Path:
    if user_config_path is None:
        return Path(PROGRESS_FILE)
    config = Path(user_config_path).resolve()
    name = ".setup_progress.json"
    if config.name != "user-config.json":
        name = f".{config.name}{name}"
    return config.with_name(name)


def load_progress(user_config_path: str | Path | None = None) -> dict[str, Any]:
    """Load saved progress from disk. Returns empty dict if none exists."""
    path = _progress_path(user_config_path)
    if not path.is_file():
        return {}
    try:
        return load_json_config(str(path))
    except (ValueError, OSError):
        logger.warning("Corrupt setup progress file; starting fresh.")
        return {}


def save_progress(
    completed_steps: list[int],
    *,
    draft: dict[str, Any] | None = None,
    user_config_path: str | Path | None = None,
) -> None:
    """Persist the list of completed step numbers."""
    path = _progress_path(user_config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {"completed_steps": sorted(set(completed_steps))}
    if draft is not None:
        data["draft"] = draft
    write_json(data, str(path), encrypt=draft is not None)
    logger.debug("Setup progress saved: steps %s", completed_steps)


def clear_progress(user_config_path: str | Path | None = None) -> None:
    """Remove the progress file after a successful full run."""
    _progress_path(user_config_path).unlink(missing_ok=True)
    logger.debug("Setup progress file cleared.")


def is_step_done(progress: dict[str, Any], step: int) -> bool:
    """Check whether *step* was already completed in a previous run."""
    return step in progress.get("completed_steps", [])
