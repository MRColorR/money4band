from __future__ import annotations

"""Setup progress tracker - serializes step completion to allow resuming."""

import logging
import os
from typing import Any

from money4band.core.dumper import write_json
from money4band.core.loader import load_json_config
from money4band.core.paths import install_dir

logger = logging.getLogger(__name__)
# Resume marker, under the install root's config dir.
PROGRESS_FILE = os.path.join(str(install_dir()), "config", ".setup_progress.json")


def load_progress() -> dict[str, Any]:
    """Load saved progress from disk. Returns empty dict if none exists."""
    if not os.path.isfile(PROGRESS_FILE):
        return {}
    try:
        return load_json_config(PROGRESS_FILE)
    except (ValueError, OSError):
        logger.warning("Corrupt setup progress file; starting fresh.")
        return {}


def save_progress(
    completed_steps: list[int], *, draft: dict[str, Any] | None = None
) -> None:
    """Persist the list of completed step numbers."""
    os.makedirs(os.path.dirname(PROGRESS_FILE), exist_ok=True)
    data: dict[str, Any] = {"completed_steps": sorted(set(completed_steps))}
    if draft is not None:
        data["draft"] = draft
    write_json(data, PROGRESS_FILE, encrypt=draft is not None)
    logger.debug("Setup progress saved: steps %s", completed_steps)


def clear_progress() -> None:
    """Remove the progress file after a successful full run."""
    if os.path.isfile(PROGRESS_FILE):
        os.remove(PROGRESS_FILE)
        logger.debug("Setup progress file cleared.")


def is_step_done(progress: dict[str, Any], step: int) -> bool:
    """Check whether *step* was already completed in a previous run."""
    return step in progress.get("completed_steps", [])
