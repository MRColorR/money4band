"""Build and validate a setup edit without exposing current credentials."""

from __future__ import annotations

import platform
import re
from copy import deepcopy
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr

from money4band.apps.user_config_merger import apply_user_config_templates
from money4band.core.loader import get_active_app_categories, get_category_entries
from money4band.docker.generator import generate_uuid, validate_uuid
from money4band.network.networker import validate_proxy_url
from money4band.network.port_manager import assign_app_ports, collect_assigned_ports
from money4band.network.proxy_policy import proxy_deployment_decision


class AppEdit(BaseModel):
    enabled: bool | None = None
    credentials: dict[str, SecretStr] = Field(default_factory=dict)


class SetupEdit(BaseModel):
    mode: Literal["direct", "proxy"] | None = None
    exit_ip_type: Literal["residential", "datacenter", "mixed"] | None = None
    filter: Literal["verified", "all", "include_restricted"] | None = None
    device_name: str | None = None
    proxy_urls: list[SecretStr] | None = Field(default=None, max_length=100)
    apps: dict[str, AppEdit] = Field(default_factory=dict)


_SECRET_FIELDS = frozenset(
    {
        "password",
        "apikey",
        "token",
        "userid",
        "cid",
        "code",
        "uuid",
        "machine_id",
        "email",
    }
)


def _credential_set(value: Any, placeholder: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value != placeholder


def setup_plan(
    saved: dict[str, Any], catalog: dict[str, Any], edit: SetupEdit
) -> tuple[dict[str, Any], dict[str, Any]]:
    config = deepcopy(saved)
    config.setdefault("apps", {})
    apply_user_config_templates(config, catalog)
    proxies = config.setdefault("proxies", {})
    if edit.mode is not None:
        proxies["enabled"] = edit.mode == "proxy"
    if edit.exit_ip_type is not None:
        proxies["exit_ip_type"] = edit.exit_ip_type
    enabled = proxies.get("enabled", False)
    if enabled and edit.filter is not None:
        proxies["app_filter"] = edit.filter
    app_filter = proxies.get("app_filter", "all")
    exit_type = proxies.get("exit_ip_type", "mixed")
    urls: list[Any]
    if edit.proxy_urls is not None:
        urls = list(
            dict.fromkeys(url.get_secret_value().strip() for url in edit.proxy_urls)
        )
        if urls:
            proxies["urls"] = urls
            proxies["url"] = urls[-1]
    else:
        urls = proxies.get("urls") or ([proxies["url"]] if proxies.get("url") else [])
        if not isinstance(urls, list):
            urls = [None]
    invalid_positions = [
        index
        for index, url in enumerate(urls, 1)
        if not isinstance(url, str) or not validate_proxy_url(url)[0]
    ]
    if invalid_positions and (edit.proxy_urls is not None or edit.mode == "proxy"):
        raise ValueError(f"Invalid proxy URL at position {invalid_positions[0]}.")
    if enabled and not urls and edit.mode is not None:
        raise ValueError("Provide at least one proxy URL.")
    device_info = config.setdefault("device_info", {})
    if edit.device_name and edit.device_name.casefold() != "yourdevicename":
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", edit.device_name):
            raise ValueError(
                "Use 1-63 letters, digits, hyphens, underscores or dots for the device name."
            )
        device_info["device_name"] = edit.device_name
    elif (
        not device_info.get("device_name")
        or device_info["device_name"].casefold() == "yourdevicename"
    ):
        hostname = re.sub(r"[^a-zA-Z0-9_.-]", "-", platform.node()).lstrip("_.-")[:63]
        device_info["device_name"] = hostname or "money4band"
    entries = {
        app["name"].lower(): app
        for category in get_active_app_categories(catalog)
        for app in get_category_entries(catalog, category, runnable_only=True)
    }
    if edit.apps.keys() - entries.keys():
        raise ValueError("The setup edit contains an app outside the active catalog.")
    reservations = collect_assigned_ports(config, include_disabled=True)
    apps: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    warnings: list[str] = []
    if invalid_positions:
        warnings.append(
            "Some saved proxy addresses are invalid. Replace the list or choose Direct."
        )
    for name, app in entries.items():
        current = config["apps"].setdefault(name, {})
        flags = app.get("flags", {})
        uuid = flags.get("uuid", {})
        generates_uuid = isinstance(uuid.get("length"), int)
        template = app.get("user_config_template", {})
        fields = (flags.keys() | template.keys()) & _SECRET_FIELDS
        patch = edit.apps.get(name)
        if patch:
            if patch.credentials.keys() - fields:
                raise ValueError(f"Unrecognized setup field for {name}.")
            for key, secret in patch.credentials.items():
                value = secret.get_secret_value()
                flag = flags.get(key, {})
                if key == "uuid" and isinstance(flag.get("length"), int):
                    prefix = flag.get("prefix", "")
                    value = value.removeprefix(prefix)
                    if not validate_uuid(value, flag["length"]):
                        raise ValueError(f"Invalid UUID for {name}.")
                    value = prefix + value
                if any(char in value for char in "\r\n\x00"):
                    raise ValueError(f"Invalid credential value for {name}.")
                if value:
                    current[key] = value
            if patch.enabled is not None:
                current["enabled"] = patch.enabled
                if patch.enabled:
                    if generates_uuid and not _credential_set(
                        current.get("uuid"), template.get("uuid")
                    ):
                        current["uuid"] = uuid.get("prefix", "") + generate_uuid(
                            uuid["length"]
                        )
                    if app.get("compose_config", {}).get("ports") and not current.get(
                        "ports"
                    ):
                        current["ports"] = assign_app_ports(
                            name,
                            app,
                            current,
                            app_index=0,
                            instance_number=0,
                            reserved_ports=reservations,
                        )
        decision = proxy_deployment_decision(app, exit_type, app_filter)
        if enabled and current.get("enabled"):
            if decision.status == "blocked":
                excluded.append({"name": name, "reason": decision.reason})
            elif decision.status in {"unverified", "restricted"}:
                warnings.append(f"{name}: {decision.reason}")
        manual_instructions = [
            instruction
            for instruction in (
                flags.get("manual", {}).get("instructions"),
                flags.get("machine_id", {}).get("claimURLBase"),
            )
            if isinstance(instruction, str) and instruction.strip()
        ]
        if uuid.get("claimURLBase"):
            manual_instructions.append(
                f"After starting the stack, use the device ID in claim_instructions_{name}.txt "
                "in the generated stack folder to claim the node in your provider account."
            )
        dashboard = app.get("dashboard")
        apps.append(
            {
                "name": name,
                "display_name": app.get("app_details", {}).get(
                    "official_name", app["name"]
                ),
                "enabled": bool(current.get("enabled")),
                "fields": [
                    {
                        "key": key,
                        "label": key.replace("_", " ").upper()
                        if key in {"apikey", "uuid"}
                        else key.title(),
                        "configured": _credential_set(
                            current.get(key), template.get(key)
                        ),
                        "sensitive": True,
                        "generated": key == "uuid" and generates_uuid,
                        "required": key in flags
                        and (key != "uuid" or not generates_uuid),
                    }
                    for key in sorted(fields)
                ],
                "manual_instructions": manual_instructions,
                "provider_url": dashboard
                if isinstance(dashboard, str) and dashboard.startswith("https://")
                else None,
                "eligibility": {
                    "status": decision.status if enabled else "direct",
                    "reason": decision.reason if enabled else "",
                    "source": decision.source if enabled else None,
                },
                "visible": not enabled or decision.status != "blocked",
            }
        )
    return config, {
        "device_name": device_info.get("device_name", ""),
        "connection": {
            "mode": "proxy" if enabled else "direct",
            "exit_ip_type": exit_type,
            "proxy_count": len(urls) - len(invalid_positions),
            "invalid_proxy_count": len(invalid_positions),
            "filter": app_filter,
        },
        "apps": apps,
        "excluded": excluded,
        "warnings": warnings,
    }


def require_setup_credentials(edit: SetupEdit, preview: dict[str, Any]) -> None:
    if preview["connection"]["mode"] == "proxy":
        if preview["connection"]["invalid_proxy_count"]:
            raise ValueError(
                "Some saved proxy addresses are invalid. Replace the list or choose Direct."
            )
        if not preview["connection"]["proxy_count"]:
            raise ValueError("Provide at least one proxy URL.")
    excluded = {item["name"] for item in preview["excluded"]}
    missing = []
    for app in preview["apps"]:
        name = app["name"]
        if not app["enabled"] or name in excluded or name not in edit.apps:
            continue
        fields = [
            field["key"]
            for field in app["fields"]
            if field["required"] and not field["configured"]
        ]
        if fields:
            missing.append(f"{name}: {', '.join(fields)}")
    if missing:
        raise ValueError("Complete the required fields for " + "; ".join(missing) + ".")
