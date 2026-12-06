from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from pathlib import Path


def reset_config(src_path: str, dest_path: str) -> None:
    """
    Resets a configuration file by copying from the source path to the destination path.

    Arguments:
    src_path -- the source file path
    dest_path -- the destination file path
    """
    try:
        logger = logging.getLogger(__name__)
        logger.info(
            f"Starting the process of resetting {os.path.basename(dest_path)}..."
        )

        if not os.path.exists(src_path):
            raise FileNotFoundError(f"Source file {src_path} does not exist.")

        target = Path(dest_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, draft_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
        os.close(fd)
        draft = Path(draft_name)
        try:
            shutil.copyfile(src_path, draft)
            _seed_app_slices_from_catalog(str(draft))
            draft.replace(target)
        finally:
            draft.unlink(missing_ok=True)
        logger.info("Successfully reset %s from %s.", dest_path, src_path)

    except FileNotFoundError as e:
        logger.error(f"File not found: {str(e)}")
        raise
    except PermissionError as e:
        logger.error(f"Permission denied: {str(e)}")
        raise
    except Exception as e:
        logger.error(f"An unexpected error occurred: {str(e)}")
        raise


def _seed_app_slices_from_catalog(user_config_path: str) -> None:
    """Apply ``user_config_template`` defaults from the catalog into user-config.

    Loads the aggregated catalog via
    :func:`money4band.core.loader.load_app_config_with_overlays` (which
    reads the folded envelope from ``m4b-config.json`` plus the per-file
    bundles under ``config/catalog/``). Silently no-ops when the
    companion ``m4b-config.json`` cannot be located or parsed - the
    caller (reset) must remain resilient in unusual filesystem layouts
    (tests, custom installs).
    """
    logger = logging.getLogger(__name__)
    config_dir = os.path.dirname(user_config_path)
    m4b_config_path = os.path.join(config_dir, "m4b-config.json")
    if not os.path.exists(m4b_config_path):
        logger.debug(
            "Skipping user_config_template seed: %s not found", m4b_config_path
        )
        return
    try:
        # Canonical decrypt-aware read + atomic encryption-preserving write:
        # raw json.load/json.dump choke on (or downgrade) an encrypted
        # user-config and are not crash-safe on the credentials file.
        from money4band.core.loader import (
            load_app_config_with_overlays,
            load_json_config,
        )

        user_config = load_json_config(user_config_path)
        app_config = load_app_config_with_overlays(
            m4b_config_path, user_config_path=user_config_path
        )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Skipping user_config_template seed: %s", exc)
        return

    from money4band.apps.user_config_merger import apply_user_config_templates

    added = apply_user_config_templates(user_config, app_config)
    if added:
        logger.info("Seeded %d app slice(s) from catalog templates.", added)

    from money4band.core.dumper import write_json

    write_json(user_config, user_config_path)


def main(
    app_config_path: str | None,
    m4b_config_path: str | None,
    user_config_path: str,
    src_path: str = "./template/user-config.json",
    dest_path: str = "./config/user-config.json",
) -> None:
    """
    Main function to call the reset_config function.

    Arguments:
    app_config_path -- unused; kept for menu dispatch call-site compatibility
    m4b_config_path -- unused; kept for menu dispatch call-site compatibility
    user_config_path -- the path to the user configuration file
    src_path -- the source file path
    dest_path -- the destination file path
    """
    reset_config(src_path=src_path, dest_path=dest_path)
