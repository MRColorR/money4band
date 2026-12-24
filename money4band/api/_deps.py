"""Shared dependencies for API routers.

Provides config-path resolution via a singleton that is configured once at
startup (``configure_paths()``) and consumed by router endpoints through
FastAPI's ``Depends()`` mechanism.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException, Request

from money4band.apps.sources import get_catalog_source
from money4band.core.loader import load_json_config


def is_direct_loopback(
    request: Request,
    allowed_hosts: Collection[str] = ("127.0.0.1", "::1"),
) -> bool:
    """Identify local API requests without a forwarding context."""
    return (
        request.client is not None
        and request.client.host in allowed_hosts
        and "forwarded" not in request.headers
        and "x-forwarded-for" not in request.headers
    )


def can_manage_installation(request: Request) -> bool:
    """Return whether middleware granted local or authenticated access."""
    return getattr(request.state, "installation_access", False) is True


def require_installation_access(request: Request) -> None:
    if not can_manage_installation(request):
        raise HTTPException(
            401, "Sign in with the API key to manage this installation."
        )


@dataclass(slots=True)
class ConfigPaths:
    """Holds resolved paths to the three main config files."""

    config_dir: str = ""
    m4b_config: str = ""
    app_config: str = ""
    user_config: str = ""
    base_dir: str = ""


# ---------------------------------------------------------------------------
# File-mtime config cache - avoids re-reading JSON on every request.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _CacheEntry:
    data: dict = field(default_factory=dict)
    mtime: float = 0.0


class _ConfigCache:
    """Thin cache keyed by file path; reloads only when mtime changes."""

    def __init__(self) -> None:
        self._entries: dict[str, _CacheEntry] = {}

    def load(self, path: str) -> dict:
        entry = self._entries.get(path)
        try:
            current_mtime = os.path.getmtime(path)
        except OSError:
            return load_json_config(path)

        if entry is not None and entry.mtime == current_mtime:
            return entry.data

        data = load_json_config(path)
        self._entries[path] = _CacheEntry(data=data, mtime=current_mtime)
        return data

    def invalidate(self, path: str | None = None) -> None:
        if path is None:
            self._entries.clear()
        else:
            self._entries.pop(path, None)


_cache = _ConfigCache()


# Module-level singleton - populated once by ``configure_paths``.
_paths = ConfigPaths()


def configure_paths(
    config_dir: str,
    base_dir: str,
    *,
    m4b_file: str = "m4b-config.json",
    app_file: str | None = None,
    user_file: str = "user-config.json",
) -> None:
    """Set the config paths for the API lifetime.

    The catalog envelope lives in ``m4b-config.json`` under a
    ``catalog`` key, so ``app_config`` aliases ``m4b_config``.
    The ``app_file`` kwarg is accepted but ignored - catalog reads go
    through :func:`money4band.core.loader.load_app_config_with_overlays`.
    """
    del app_file
    _paths.config_dir = config_dir
    _paths.base_dir = base_dir
    _paths.m4b_config = os.path.join(config_dir, m4b_file)
    _paths.app_config = _paths.m4b_config
    _paths.user_config = os.path.join(config_dir, user_file)


def get_paths() -> ConfigPaths:
    """Return the resolved config paths (use as a FastAPI dependency)."""
    return _paths


def load_m4b_config() -> dict:
    """Load and return m4b-config.json (cached by file mtime)."""
    return _cache.load(_paths.m4b_config)


def load_app_config(paths: ConfigPaths | None = None) -> dict:
    """Resolve the catalog from the current source entries and user overrides."""
    from money4band.core.loader import load_app_config_with_overlays

    paths = paths or _paths
    return load_app_config_with_overlays(
        paths.m4b_config, user_config_path=paths.user_config
    )


def initial_setup_config(paths: ConfigPaths) -> dict[str, Any] | None:
    """Read first-run defaults without creating an installation."""
    if os.path.exists(paths.user_config):
        return None

    from money4band.api.server import _api_key

    template = os.path.join(paths.base_dir, "template", "user-config.json")
    config = load_json_config(template)
    if _api_key:
        config.setdefault("m4b_dashboard", {})["api_key"] = _api_key
    return config


def load_user_config() -> dict:
    """Load and return user-config.json (cached by file mtime)."""
    return _cache.load(_paths.user_config)


# Keys that are never category containers.
_NON_CATEGORY_KEYS = frozenset({"app_config_version"})


def get_app_categories(app_config: dict | None = None) -> dict:
    """Return the ``{category_name: {active, entries}}`` mapping.

    Supports two config layouts:
    * Wrapped:  ``{"categories": {"supported": {...}, ...}}``
    * Flat:     ``{"supported": {...}, "deprecated": {...}, ...}``
    """
    if app_config is None:
        app_config = load_app_config()

    # Prefer explicit "categories" envelope when present.
    cats = app_config.get("categories")
    if isinstance(cats, dict) and cats:
        return cats

    # Fall back to flat layout - every top-level dict with an "entries" key.
    return {
        k: v
        for k, v in app_config.items()
        if k not in _NON_CATEGORY_KEYS and isinstance(v, dict) and "entries" in v
    }


def iter_all_apps(
    app_config: dict | None = None,
) -> list[tuple[str, dict, dict]]:
    """Yield ``(category_name, category_data, app_entry)`` for every app.

    Avoids duplicating the nested category->entries loop in every consumer.
    """
    categories = get_app_categories(app_config)
    return [
        (cat_name, cat_data, app)
        for cat_name, cat_data in categories.items()
        for app in cat_data.get("entries", [])
    ]


# ---------------------------------------------------------------------------
# Provenance helpers
# ---------------------------------------------------------------------------
#
# ``source`` is the configured catalog name, or ``apps.d`` for a user overlay.


def resolve_source(entry: dict) -> str:
    """Return the catalog name assigned by the loader."""
    return get_catalog_source(entry)


def is_managed_by_m4b(category: str, source: str) -> bool:
    """Return True when M4B ships + maintains this entry.

    Only ``supported`` entries from the ``builtin`` catalog are considered
    fully managed. Newcomers, deprecated, and overlay entries are not.
    """
    return category == "supported" and source == "builtin"


def get_picked_referrals() -> dict[str, str]:
    """Return the ``settings.picked_referrals`` map from user-config.

    Returns an empty dict before setup or when no selections are saved.
    """
    try:
        user = load_user_config()
    except FileNotFoundError:
        return {}
    settings = user.get("settings") if isinstance(user, dict) else None
    if not isinstance(settings, dict):
        return {}
    picked = settings.get("picked_referrals")
    if not isinstance(picked, dict):
        return {}
    return {str(k): str(v) for k, v in picked.items() if isinstance(v, str)}


def _weights_path() -> str:
    """Use the running release's weights, or the source checkout's file."""
    from money4band.apps.contributor_pool import WEIGHTS_RELATIVE_PATH

    base = getattr(sys, "_MEIPASS", None) or _paths.base_dir or os.getcwd()
    return os.path.join(base, WEIGHTS_RELATIVE_PATH)


def load_contributor_weights() -> dict[str, float]:
    """Return the cached contributor weights map (keyed by mtime)."""
    from money4band.apps.contributor_pool import load_weights

    path = _weights_path()
    cache_key = f"weights::{path}"
    try:
        current_mtime = os.path.getmtime(path)
    except OSError:
        # No weights.json shipped - picker falls back to uniform random.
        return {}
    entry = _cache._entries.get(cache_key)  # noqa: SLF001
    if entry is not None and entry.mtime == current_mtime:
        return entry.data  # type: ignore[return-value]
    data = load_weights(path)
    _cache._entries[cache_key] = _CacheEntry(  # noqa: SLF001
        data=data,  # type: ignore[arg-type]
        mtime=current_mtime,
    )
    return data


def pick_referral_url(
    app_name: str, referrals: list[dict], picked: dict[str, str]
) -> str:
    """Resolve the effective referral URL for an app.

    Preference order:
      1. ``settings.picked_referrals[<app_name lowercase>]`` when set.
      2. Weighted-random pick across the referrals pool, where every
         referral's weight is the contributor's entry in
         ``weights.json`` (``0`` when the contributor is absent;
         all-zero pools fall back to uniform random).
      3. Empty string when the pool has no usable entries.

    The picker is pure: the whole pool is considered on every call.
    Determinism comes from sticky picks stored in user-config.
    """
    from money4band.apps.contributor_pool import resolve_referral_url

    return resolve_referral_url(
        app_name,
        referrals,
        weights=load_contributor_weights(),
        sticky=picked,
    )


def normalize_referrals(raw: Any) -> list[dict]:
    """Return the referrals pool as a list of plain dicts.

    Unknown/malformed entries are dropped silently - the API contract
    only promises well-formed referrals.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        out.append(
            {
                "url": url.strip(),
                "contributor": str(item.get("contributor") or "MRColorR"),
                **(
                    {"code": item["code"].strip()}
                    if isinstance(item.get("code"), str) and item["code"].strip()
                    else {}
                ),
                "added": item["added"] if isinstance(item.get("added"), str) else None,
                "verified": bool(item.get("verified", False)),
                "verified_by": [
                    str(v)
                    for v in (item.get("verified_by") or [])
                    if isinstance(v, str)
                ],
            }
        )
    return out
