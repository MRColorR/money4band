"""Decide which selected apps can use a managed proxy tunnel."""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import yaml

from money4band.core.catalog_store import CATEGORIES, read_entries_dir
from money4band.core.loader import (
    get_active_app_categories,
    get_category_entries,
    retired_app_names,
)
from money4band.core.paths import install_dir


class ProxyPolicyError(ValueError):
    """The selected deployment has no safe proxy route."""


@dataclass(frozen=True)
class ProxyDecision:
    status: Literal["verified", "unverified", "restricted", "blocked"]
    reason: str
    source: str | None = None
    provider_restricted: bool = False


def assess_proxy_app(app: dict[str, Any], exit_type: str = "mixed") -> ProxyDecision:
    details = app.get("app_details", {})
    policy = details.get("ip_policy", {})
    source = policy.get("proxy_source") or details.get("tos_url")
    if not isinstance(source, str) or not source.startswith(("https://", "http://")):
        source = None
    notes = policy.get("proxy_notes")
    if not isinstance(notes, str) or not notes.strip():
        notes = None
    if details.get("status") == "retired":
        return ProxyDecision("blocked", notes or "this app was retired", source)
    if policy.get("proxy_supported") is False:
        return ProxyDecision(
            "blocked", notes or "Money4Band keeps this tunnel route disabled", source
        )
    network_mode = app.get("compose_config_proxy", {}).get(
        "network_mode", app.get("compose_config", {}).get("network_mode")
    )
    if network_mode != "service:proxy":
        return ProxyDecision(
            "blocked", "the app has no Compose route to the proxy tunnel"
        )
    if policy.get("proxy") is False:
        return ProxyDecision(
            "blocked",
            notes or "proxy use is disabled for this app in the catalog",
            source,
            provider_restricted=True,
        )
    if exit_type in {"residential", "datacenter"}:
        if policy.get(exit_type) is False:
            return ProxyDecision(
                "blocked",
                f"{exit_type} exit IPs are unsupported",
                source,
                provider_restricted=True,
            )
        if policy.get("proxy") is True and policy.get(exit_type) is True:
            return ProxyDecision(
                "verified", f"proxy use and {exit_type} exit IPs are documented", source
            )
    elif policy.get("proxy") is True:
        return ProxyDecision(
            "unverified",
            "proxy use is documented but the exit IP type is unknown",
            source,
        )
    return ProxyDecision(
        "unverified",
        notes or "proxy permission or exit IP support is unverified",
        source,
    )


def proxy_deployment_decision(
    app: dict[str, Any], exit_type: str, app_filter: str
) -> ProxyDecision:
    decision = assess_proxy_app(app, exit_type)
    if app_filter == "include_restricted" and decision.provider_restricted:
        return replace(
            decision,
            status="restricted",
            reason="Provider restriction: " + decision.reason,
        )
    if app_filter == "verified" and decision.status == "unverified":
        return ProxyDecision(
            "blocked", "Verified apps only: " + decision.reason, decision.source
        )
    return decision


def proxy_plan(
    catalog: dict[str, Any], user_config: dict[str, Any]
) -> dict[str, ProxyDecision]:
    proxies = user_config.get("proxies", {})
    if not proxies.get("enabled"):
        return {}
    exit_type = proxies.get("exit_ip_type", "mixed")
    app_filter = proxies.get("app_filter", "all")
    selected = user_config.get("apps", {})
    return {
        app["name"].lower(): proxy_deployment_decision(app, exit_type, app_filter)
        for category in get_active_app_categories(catalog)
        for app in get_category_entries(catalog, category)
        if selected.get(app["name"].lower(), {}).get("enabled")
        and (app.get("app_details") or {}).get("status") != "retired"
    }


def blocked_proxy_apps(plan: dict[str, ProxyDecision]) -> dict[str, str]:
    return {
        name: decision.reason
        for name, decision in plan.items()
        if decision.status == "blocked"
    }


def require_proxy_app(plan: dict[str, ProxyDecision]) -> None:
    excluded = blocked_proxy_apps(plan)
    if excluded and len(excluded) == len(plan):
        details = "; ".join(f"{name}: {reason}" for name, reason in excluded.items())
        raise ProxyPolicyError(
            f"No selected apps can use the configured proxy. {details}"
        )


def _shipped_catalog_root() -> Path:
    bundle_dir = getattr(sys, "_MEIPASS", None)
    return (Path(bundle_dir) if bundle_dir else install_dir()) / "config" / "catalog"


def _saved_retired_app_names(catalog: dict[str, Any]) -> set[str]:
    archived = read_entries_dir(_shipped_catalog_root(), "deprecated")
    return retired_app_names(catalog) | {
        entry["name"].lower()
        for entry in archived
        if isinstance(entry.get("name"), str)
        and (entry.get("app_details") or {}).get("status") == "retired"
    }


def saved_service_retired(service: str, catalog: dict[str, Any]) -> bool:
    """Check a container service even when its old Compose file is gone."""
    return service in _saved_retired_app_names(catalog)


def check_proxy_compose(
    path: str | Path, catalog: dict[str, Any], config: dict[str, Any]
) -> None:
    with Path(path).open(encoding="utf-8") as file:
        services = (yaml.safe_load(file) or {}).get("services", {})
    retired = set(services) & _saved_retired_app_names(catalog)
    if retired:
        names = ", ".join(sorted(retired))
        raise ProxyPolicyError(
            f"Regenerate the stack before starting. Retired apps: {names}."
        )
    proxy_settings = config.get("proxies", {})
    proxy_selected = proxy_settings.get("enabled")
    if proxy_selected is False and "proxy" in services:
        raise ProxyPolicyError(
            "Direct is selected. Regenerate the saved proxy stack before starting."
        )
    if not proxy_selected and "proxy" not in services:
        return

    route = proxy_settings.get("exit_ip_type", "mixed")
    app_filter = proxy_settings.get("app_filter", "all")
    effective_entries = {
        app["name"].lower(): app
        for category in get_active_app_categories(catalog)
        for app in get_category_entries(catalog, category)
    }
    shipped_root = _shipped_catalog_root()
    shipped_entries = {
        app["name"].lower(): app
        for category in CATEGORIES
        for app in read_entries_dir(shipped_root, category)
        if isinstance(app.get("name"), str)
    }
    violations = {}
    for name, service in services.items():
        if name in {"proxy", "watchtower"}:
            continue
        entry = effective_entries.get(name)
        shipped = shipped_entries.get(name)
        if shipped is not None:
            shipped_policy = (shipped.get("app_details") or {}).get("ip_policy") or {}
            # A hidden source or duplicate catalog entry cannot reopen a route
            # that the shipped integration has explicitly disabled.
            if entry is None or shipped_policy.get("proxy_supported") is False:
                entry = shipped
        decision = (
            proxy_deployment_decision(entry, route, app_filter) if entry else None
        )
        if decision and decision.status == "blocked":
            violations[name] = decision.reason
        elif "proxy" not in services or service.get("network_mode") != "service:proxy":
            violations[name] = (
                "the saved stack does not connect this service to the proxy tunnel"
            )

    if violations:
        details = "; ".join(f"{name}: {reason}" for name, reason in violations.items())
        raise ProxyPolicyError(f"Regenerate the stack before starting. {details}")
