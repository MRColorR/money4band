"""Check M4B-managed deployment plans against installed proxy policy."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from money4band.core.loader import get_all_app_categories, get_category_entries


class ProxyPolicyError(ValueError):
    """A deployment plan conflicts with an explicit catalog restriction."""


def _catalog_entries(catalog: dict) -> dict[str, dict]:
    return {
        entry["name"].lower(): entry
        for category in get_all_app_categories(catalog)
        for entry in get_category_entries(catalog, category)
        if isinstance(entry.get("name"), str)
    }


def _entry_denial(entry: dict) -> str | None:
    details = entry.get("app_details") or {}
    if (details.get("ip_policy") or {}).get("proxy") is not False:
        return None
    result = f"{entry['name']} disallows proxy routing"
    url = details.get("tos_url")
    if isinstance(url, str):
        try:
            parts = urlsplit(url)
            if (
                parts.scheme in ("https", "http")
                and parts.hostname
                and parts.username is None
                and parts.password is None
            ):
                # Policy messages never need query strings, credentials or fragments.
                result += f" ({parts.scheme}://{parts.netloc}{parts.path})"
        except ValueError:
            pass
    return result


def with_installed_proxy_policy(catalog: dict, config_path: str) -> dict:
    """Keep installed built-in denials independent of catalog source selection."""
    from money4band.core.catalog_store import CATEGORIES, catalog_root, read_entries_dir

    roots = [catalog_root(config_path)]
    if bundle_dir := getattr(sys, "_MEIPASS", None):
        bundled = Path(bundle_dir) / "config" / "catalog"
        if bundled != roots[0]:
            roots.append(bundled)
    denials = {}
    for root in roots:
        for category in CATEGORIES:
            for entry in read_entries_dir(root, category):
                name = entry.get("name")
                if isinstance(name, str) and (reason := _entry_denial(entry)):
                    denials[name.lower()] = reason
    return {**catalog, "_installed_proxy_denials": denials}


def load_deployment_catalog(
    config_path: str, user_config_path: str, *, offline: bool = True
) -> dict:
    from money4band.core.loader import load_app_config_with_overlays

    catalog = load_app_config_with_overlays(
        config_path, user_config_path=user_config_path, offline=offline
    )
    return with_installed_proxy_policy(catalog, config_path)


def proxy_denial(catalog: dict, service: str) -> str | None:
    name = service.lower()
    return catalog.get("_installed_proxy_denials", {}).get(name) or _entry_denial(
        _catalog_entries(catalog).get(name, {})
    )


def _enforce(catalog: dict, names: list[str], instance: str) -> None:
    denials = [
        reason for name in sorted(names) if (reason := proxy_denial(catalog, name))
    ]
    if denials:
        raise ProxyPolicyError(
            f"{instance}: {'; '.join(denials)}. Disable the listed apps in this "
            "proxy stack or choose a direct connection explicitly, then regenerate."
        )


def _shares_tunnel(services: dict[str, dict], service: str) -> bool:
    seen: set[str] = set()
    while service not in seen:
        seen.add(service)
        mode = services.get(service, {}).get("network_mode")
        if not isinstance(mode, str) or not mode.startswith("service:"):
            return False
        service = mode.removeprefix("service:")
        if service == "proxy":
            return True
    return False


def check_config_proxy_policy(
    catalog: dict,
    user_config: dict,
    *,
    instance: str = "stack",
    force_proxy: bool = False,
    policy_catalog: dict | None = None,
) -> None:
    """Check all services that would be generated from this configuration."""
    proxy_enabled = force_proxy or user_config.get("proxies", {}).get("enabled", False)
    services: dict[str, dict] = {}
    for category in get_all_app_categories(catalog):
        if not catalog[category].get("active"):
            continue
        for entry in get_category_entries(catalog, category):
            name = entry["name"].lower()
            if not user_config.get("apps", {}).get(name, {}).get("enabled"):
                continue
            mode = (entry.get("compose_config") or {}).get("network_mode")
            if proxy_enabled:
                mode = (entry.get("compose_config_proxy") or {}).get(
                    "network_mode", mode
                )
            services[name] = {"network_mode": mode}
    _enforce(
        catalog if policy_catalog is None else policy_catalog,
        [name for name in services if _shares_tunnel(services, name)],
        instance,
    )


def check_saved_proxy_policy(
    catalog: dict,
    compose: str | Path | list[str],
    profiles: tuple[str, ...] = (),
    *,
    instance: str = "stack",
    env_file: str | None = None,
) -> None:
    """Check effective network modes in M4B's saved Compose files."""
    from money4band.docker.helper import read_env_var

    paths = compose if isinstance(compose, list) else [compose]
    services: dict[str, dict[str, Any]] = {}
    for filename in paths:
        try:
            data = yaml.safe_load(Path(filename).read_text(encoding="utf-8")) or {}
            for name, service in (data.get("services") or {}).items():
                services.setdefault(name, {}).update(service or {})
        except (OSError, yaml.YAMLError, AttributeError, TypeError) as exc:
            raise ProxyPolicyError(
                f"{instance}: could not check the saved Compose file. Regenerate the stack."
            ) from exc

    active = set(profiles)
    env_profiles = os.environ.get("COMPOSE_PROFILES")
    if env_profiles is None and env_file is not None:
        env_profiles = read_env_var(env_file, "COMPOSE_PROFILES")
    active.update(
        profile.strip()
        for profile in (env_profiles or "").split(",")
        if profile.strip()
    )
    selected = {
        name
        for name, service in services.items()
        if not service.get("profiles")
        or "*" in active
        or active.intersection(service["profiles"])
    }
    _enforce(
        catalog, [name for name in selected if _shares_tunnel(services, name)], instance
    )


def saved_instance_profiles(
    directory: Path, profiles: tuple[str, ...]
) -> tuple[str, ...]:
    from money4band.core.loader import load_json_config
    from money4band.docker.helper import get_active_profiles

    user = directory / "user-config.json"
    app = directory / "app-config.json"
    if user.is_file() and app.is_file():
        return tuple(
            get_active_profiles(
                load_json_config(str(user), read_only=True),
                load_json_config(str(app), read_only=True),
            )
        )
    return tuple(dict.fromkeys((*profiles, "proxy")))


def check_saved_stacks(
    catalog: dict,
    *,
    main_compose: str | list[str] | None = "./docker-compose.yaml",
    main_env: str = "./.env",
    instances_dir: str = "m4b_proxy_instances",
    profiles: tuple[str, ...] = (),
    excluded_instances: set[str] | None = None,
) -> None:
    if main_compose:
        check_saved_proxy_policy(
            catalog, main_compose, profiles, instance="main stack", env_file=main_env
        )
    root = Path(instances_dir)
    if root.is_dir():
        for directory in sorted(root.iterdir()):
            if excluded_instances and directory.name in excluded_instances:
                continue
            compose = directory / "docker-compose.yaml"
            if compose.is_file():
                check_saved_proxy_policy(
                    catalog,
                    compose,
                    saved_instance_profiles(directory, profiles),
                    instance=directory.name,
                    env_file=str(directory / ".env"),
                )


def check_instance_config(
    catalog: dict, directory: str | Path, *, force_proxy: bool = False
) -> bool:
    """Check regeneration using the saved route and the current installed policy."""
    from money4band.core.loader import load_json_config

    directory = Path(directory)
    user_path = directory / "user-config.json"
    if not user_path.is_file():
        return False
    app_path = directory / "app-config.json"
    check_config_proxy_policy(
        load_json_config(str(app_path), read_only=True)
        if app_path.is_file()
        else catalog,
        load_json_config(str(user_path), read_only=True),
        instance=directory.name,
        force_proxy=force_proxy,
        policy_catalog=catalog,
    )
    return True
