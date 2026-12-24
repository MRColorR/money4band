"""Plan an import from local configuration text without starting services."""

from __future__ import annotations

import copy
import json
import re
import secrets
import threading
from dataclasses import dataclass, field
from typing import Any

from money4band.apps.user_config_merger import apply_user_config_templates
from money4band.core.backup import create_backup
from money4band.core.crypto import is_encrypted
from money4band.core.dumper import write_json
from money4band.core.loader import (
    get_active_app_categories,
    get_category_entries,
    load_app_config_with_overlays,
    load_json_config,
)
from money4band.network.networker import validate_proxy_url
from money4band.network.proxy_policy import (
    blocked_proxy_apps,
    proxy_plan,
    require_proxy_app,
)

IMPORT_FORMATS = ("m4b-4.11", "cashfactory", "internetincome")
MAX_IMPORT_CHARS = 256 * 1024
_save_lock = threading.Lock()

# Source fields from the user-edited formats at CashFactory a430d1b and
# InternetIncome 4ebf4b0. Each destination is a Money4Band app field.
_CASHFACTORY = {
    "honeygain": {"email": "HONEYGAIN_EMAIL", "password": "HONEYGAIN_PASSWD"},
    "iproyalpawns": {"email": "IPROYALPAWNS_EMAIL", "password": "IPROYALPAWNS_PASSWD"},
    "packetstream": {"cid": "PACKETSTREAM_CID"},
    "traffmonetizer": {"token": "TRAFFMONETIZER_TOKEN"},
    "repocket": {"apikey": "RP_API_KEY"},
    "proxylite": {"userid": "PROXYLITE_USER_ID"},
    "proxyrack": {"uuid": "PROXYRACK_HOST_UUID"},
    "earnfm": {"apikey": "EARNFM_APIKEY"},
}
_INTERNETINCOME = {
    "antgain": {"apikey": "ANTGAIN_API_KEY"},
    "bitping": {"email": "BITPING_EMAIL", "password": "BITPING_PASSWORD"},
    "earnfm": {"apikey": "EARN_FM_API"},
    "honeygain": {"email": "HONEYGAIN_EMAIL", "password": "HONEYGAIN_PASSWORD"},
    "iproyalpawns": {"email": "IPROYALS_EMAIL", "password": "IPROYALS_PASSWORD"},
    "packetstream": {"cid": "PACKETSTREAM_CID"},
    "proxylite": {"userid": "PROXYLITE_USER_ID"},
    "proxyrack": {"apikey": "PROXYRACK_API"},
    "repocket": {"apikey": "REPOCKET_API"},
    "titan": {"hash": "TITAN_HASH"},
    "traffmonetizer": {"token": "TRAFFMONETIZER_TOKEN"},
    "mystnode": {},
}

# Only app slices in the 4.11.9 template are eligible for a legacy import.
_LEGACY_FIELDS = {
    "bitping": ("email", "password"),
    "earnfm": ("apikey",),
    "honeygain": ("email", "password"),
    "iproyalpawns": ("email", "password"),
    "mystnode": ("ports",),
    "packetstream": ("cid",),
    "proxybase": (),
    "proxylite": ("userid",),
    "proxyrack": ("apikey", "uuid"),
    "repocket": ("apikey",),
    "traffmonetizer": ("token",),
}
_LEGACY_UNSUPPORTED = (
    "dawn",
    "earnapp",
    "gradient",
    "grass",
    "packetshare",
    "peer2profit",
    "speedshare",
    "teneo",
    "wipter",
)
_CREDENTIALS = frozenset(
    {"email", "password", "apikey", "userid", "uuid", "cid", "token", "hash"}
)
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z_0-9]*)\s*=\s*(.*)")
_EXPRESSION = re.compile(r"\$(?:[a-zA-Z_{(]|\d)|`")
_PLACEHOLDER = re.compile(r"(?:sdk-node-)?<[^<>]*>")
_DEVICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")


class SetupImportError(ValueError):
    """An invalid input or format, described without including private values."""


@dataclass
class SetupImportPlan:
    source: str
    config: dict[str, Any] = field(repr=False)
    changes: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def preview(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "changes": self.changes[:],
            "skipped": self.skipped[:],
        }


def _literal(raw: str) -> str:
    """Read a portable literal value. Substitution and evaluation are excluded."""
    if not raw or raw.startswith("#"):
        return ""
    if raw[0] in "'\"":
        quote = raw[0]
        match = re.fullmatch(rf"{quote}((?:\\.|[^{quote}\\])*){quote}\s*(?:#.*)?", raw)
        if match is None:
            raise ValueError
        value = match[1]
        if quote == "'":
            return value.replace("\\'", "'")
        if _EXPRESSION.search(value) or re.search(r"\\[^\\\"]", value):
            raise ValueError
        return re.sub(r"\\([\\\"])", r"\1", value)
    value = re.split(r"\s+#", raw, maxsplit=1)[0].rstrip()
    if _EXPRESSION.search(value) or any(char in value for char in "'\"\\"):
        raise ValueError
    return value


def _parse_assignments(
    text: str, keys: set[str], foreign_keys: set[str], plan: SetupImportPlan
) -> dict[str, str]:
    values: dict[str, str] = {}
    seen: set[str] = set()
    for line in text.splitlines():
        match = _ASSIGNMENT.fullmatch(line.strip())
        if match is None:
            continue
        key, raw = match.groups()
        if key in foreign_keys:
            raise SetupImportError(
                "This file contains settings from the other supported text format."
            )
        if key not in keys:
            continue
        if key in seen:
            raise SetupImportError(
                f"{key} is defined more than once. Keep one value and retry."
            )
        seen.add(key)
        try:
            values[key] = _literal(raw)
        except ValueError:
            plan.skipped.append(
                f"{key} needs a literal value or re-entry in Money4Band."
            )
    if not seen - {"DEVICE_NAME"}:
        raise SetupImportError("No recognized settings for the selected import format.")
    return values


def _usable(value: Any, placeholder: Any = None) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value != placeholder
        and _PLACEHOLDER.fullmatch(value) is None
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _valid_field(key: str, value: Any, placeholder: Any) -> bool:
    if key == "ports":
        return (
            isinstance(value, list)
            and bool(value)
            and all(_valid_port(port) for port in value)
            and len(set(value)) == len(value)
        )
    if not _usable(value, placeholder):
        return False
    if key == "uuid":
        return re.fullmatch(r"[0-9a-fA-F]{64}", value) is not None
    if key == "email":
        return re.fullmatch(r"[^@\s]+@[^@\s]+", value) is not None
    return True


def _valid_port(value: Any) -> bool:
    return type(value) is int and 1 <= value <= 65535


def _catalog_entries(app_config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    entries = {}
    for category in get_active_app_categories(app_config):
        if category not in {"supported", "newcomers", "deprecated"}:
            continue
        for app in get_category_entries(app_config, category, runnable_only=True):
            status = app.get("app_details", {}).get("status")
            if status == "standalone" or (
                status == "deprecated" and category != "deprecated"
            ):
                continue
            entries[app["name"].lower()] = app
    return entries


def _apply_app(
    plan: SetupImportPlan,
    entries: dict[str, dict[str, Any]],
    name: str,
    fields: dict[str, Any],
    *,
    selected: bool,
) -> None:
    if not fields and not selected:
        return
    entry = entries.get(name)
    if not entry:
        plan.skipped.append(f"{name} is unavailable in the Money4Band catalog.")
        return
    template = entry.get("user_config_template", {})
    current = plan.config.setdefault("apps", {}).setdefault(name, {"enabled": False})
    required = _CREDENTIALS & entry.get("flags", {}).keys()
    kept = {
        key
        for key in required | (_CREDENTIALS & fields.keys())
        if _valid_field(key, current.get(key), template.get(key))
    }
    offered = {
        key
        for key in fields.keys() & _CREDENTIALS
        if _valid_field(key, fields[key], template.get(key))
    }
    shared = kept & offered
    if (
        kept
        and offered
        and (not shared or any(current[key] != fields[key] for key in shared))
    ):
        plan.skipped.append(
            f"{name}: kept saved credentials. Import a matching account or edit the credentials in Money4Band."
        )
        return
    changed = []
    for key, value in fields.items():
        if key not in template:
            plan.skipped.append(
                f"{name}.{key} has no equivalent in the active app definition."
            )
            continue
        if not _valid_field(key, value, template.get(key)):
            if value != template.get(key) and (value or key == "ports"):
                plan.skipped.append(f"{name}.{key} needs a supported value.")
            continue
        if key in kept or (
            key == "ports" and current.get("enabled") and current.get(key)
        ):
            if value != current.get(key):
                plan.skipped.append(f"{name}.{key}: kept the saved value.")
        elif value != current.get(key):
            current[key] = copy.deepcopy(value)
            changed.append(key)

    if selected and not current.get("enabled"):
        missing = [
            key
            for key in sorted(required)
            if not _valid_field(key, current.get(key), template.get(key))
        ]
        if missing or "manual" in entry.get("flags", {}):
            detail = ", ".join(missing) or "the provider enrollment step"
            plan.skipped.append(f"{name} stays disabled until you complete {detail}.")
        elif kept:
            plan.skipped.append(f"{name}: kept the saved disabled selection.")
        else:
            current["enabled"] = True
            changed.append("enabled")
    if changed:
        plan.changes.append(f"{name}: {', '.join(changed)}")


def _apply_device(plan: SetupImportPlan, value: Any) -> None:
    if not _usable(value, "yourDeviceName"):
        return
    if not _DEVICE_NAME.fullmatch(value):
        plan.skipped.append(
            "Device name contains characters that cannot be used in a managed stack."
        )
        return
    device = plan.config.setdefault("device_info", {})
    current = device.get("device_name")
    if _usable(current, "yourDeviceName"):
        if current != value:
            plan.skipped.append("Kept the saved device name.")
    else:
        device["device_name"] = value
        plan.changes.append("Device name")


def _set_imported_setting(
    plan: SetupImportPlan, section: str, key: str, value: Any, label: str
) -> None:
    settings = plan.config.setdefault(section, {})
    if settings.get(key) != value:
        settings[key] = value
        plan.changes.append(label)


def _import_assignments(
    text: str, plan: SetupImportPlan, entries: dict[str, dict[str, Any]], existing: bool
) -> None:
    cashfactory = plan.source == "cashfactory"
    mapping = _CASHFACTORY if cashfactory else _INTERNETINCOME
    unsupported = (
        ("EARNAPP_DEVICE_ID", "PEER2PROFIT_EMAIL", "RP_EMAIL")
        if cashfactory
        else (
            "PROXYBASE_ACCOUNT_ID",
            "PEER2PROFIT_EMAIL",
            "UR_AUTH_TOKEN",
            "IDLEPAY_KEY",
            "WIPTER_EMAIL",
            "GRASS_EMAIL",
            "EBESUCHER_USERNAME",
            "ADNADE_USERNAME",
        )
    )
    options = (
        {"_COMPOSE_PROJECT_NAME", "_COMPOSE_PROJECT_STACK_ID"}
        if cashfactory
        else {
            "AUTO_UPDATE_CONTAINERS",
            "USE_PROXIES",
            "MYSTERIUM",
            "EARNAPP",
            "CLOSE_ALL_PORTS",
        }
    )
    keys = {key for fields in mapping.values() for key in fields.values()}
    other_mapping = _INTERNETINCOME if cashfactory else _CASHFACTORY
    foreign_keys = {
        key for fields in other_mapping.values() for key in fields.values()
    } - keys
    values = _parse_assignments(
        text, keys | options | set(unsupported) | {"DEVICE_NAME"}, foreign_keys, plan
    )
    if not cashfactory and (
        values.get("USE_PROXIES", "false").casefold() not in {"", "false"}
        or any(note.startswith("USE_PROXIES ") for note in plan.skipped)
    ):
        raise SetupImportError(
            "InternetIncome proxy setups use a separate proxy list and are outside the supported import."
        )
    _apply_device(plan, values.get("DEVICE_NAME"))
    for name, mapping_fields in mapping.items():
        fields = {
            dest: values[src]
            for dest, src in mapping_fields.items()
            if src in values and _usable(values[src])
        }
        selected = bool(fields) or (
            name == "mystnode" and values.get("MYSTERIUM") == "true"
        )
        if name == "mystnode" and selected:
            plan.skipped.append(
                "mystnode needs provider enrollment and a port selection in Money4Band."
            )
            continue
        _apply_app(plan, entries, name, fields, selected=selected)
    for key in unsupported:
        if _usable(values.get(key)):
            plan.skipped.append(
                f"{key} has no verified equivalent in this Money4Band setup."
            )
    if cashfactory and any(
        plan.config["apps"].get(name, {}).get("enabled") for name in mapping
    ):
        plan.skipped.append(
            "Review enabled apps. CashFactory also lets you disable services in its Compose file."
        )
    if not cashfactory and values.get("EARNAPP") == "true":
        plan.skipped.append("EarnApp is unavailable in the Money4Band catalog.")
    if (
        not cashfactory
        and values.get("AUTO_UPDATE_CONTAINERS") in {"true", "false"}
        and not existing
    ):
        _set_imported_setting(
            plan,
            "watchtower",
            "enabled",
            values["AUTO_UPDATE_CONTAINERS"] == "true",
            "Container auto-update setting",
        )


def _unique_json_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise SetupImportError(
            "A field in the Money4Band 4.11 file is defined more than once."
        )
    return values


def _load_legacy(text: str) -> dict[str, Any]:
    if is_encrypted(text):
        raise SetupImportError(
            "This encrypted file is outside the supported Money4Band 4.11 import format."
        )
    try:
        old = json.loads(text, object_pairs_hook=_unique_json_fields)
    except SetupImportError:
        raise
    except (ValueError, RecursionError):
        raise SetupImportError("The Money4Band 4.11 file is not valid JSON.") from None
    if (
        not isinstance(old, dict)
        or "settings" in old
        or not isinstance(old.get("apps"), dict)
        or not isinstance(old.get("device_info"), dict)
    ):
        raise SetupImportError(
            "Expected a Money4Band 4.11 user configuration with app and device settings."
        )
    for section in ("user", "proxies", "watchtower", "m4b_dashboard", "notifications"):
        if section in old and not isinstance(old[section], dict):
            raise SetupImportError(
                f"The Money4Band 4.11 {section} section must be an object."
            )
    return old


def _import_legacy(
    text: str, plan: SetupImportPlan, entries: dict[str, dict[str, Any]], existing: bool
) -> None:
    old = _load_legacy(text)
    _apply_device(plan, old["device_info"].get("device_name"))
    for name, allowlist in _LEGACY_FIELDS.items():
        old_app = old["apps"].get(name, {})
        if not isinstance(old_app, dict):
            plan.skipped.append(f"{name}: expected an app settings object.")
            continue
        fields = {key: old_app[key] for key in allowlist if key in old_app}
        _apply_app(plan, entries, name, fields, selected=old_app.get("enabled") is True)
    for name in _LEGACY_UNSUPPORTED:
        old_app = old["apps"].get(name)
        if isinstance(old_app, dict) and old_app.get("enabled") is True:
            plan.skipped.append(f"{name} is unavailable in the Money4Band catalog.")

    old_proxy = old.get("proxies", {})
    if old_proxy.get("enabled") is True:
        if existing or plan.config.get("proxies", {}).get("enabled"):
            plan.skipped.append("Kept the saved connection route.")
        else:
            url = old_proxy.get("url")
            if not _usable(url) or not validate_proxy_url(url)[0]:
                raise SetupImportError(
                    "This Money4Band 4.11 setup needs a valid primary proxy URL."
                )
            plan.config.setdefault("proxies", {}).update(enabled=True, url=url)
            plan.changes.append("Primary proxy route")
            plan.skipped.append(
                "Separate 4.11 proxy instances and their state are outside this file."
            )

    if existing:
        return
    for key, default in (("Nickname", "yourNickname"), ("email", "your@mail.com")):
        value = old.get("user", {}).get(key)
        if _valid_field(key, value, default):
            saved = plan.config.get("user", {}).get(key)
            if not _valid_field(key, saved, default):
                _set_imported_setting(
                    plan, "user", key, value, f"User {key.casefold()}"
                )
            elif saved != value:
                plan.skipped.append(f"Kept the saved user {key.casefold()}.")
    for section in ("watchtower", "m4b_dashboard"):
        value = old.get(section, {}).get("enabled")
        if isinstance(value, bool):
            label = (
                "Dashboard enabled setting"
                if section == "m4b_dashboard"
                else "Container auto-update setting"
            )
            _set_imported_setting(plan, section, "enabled", value, label)
    ports = old.get("m4b_dashboard", {}).get("ports")
    if isinstance(ports, list) and len(ports) == 1 and _valid_port(ports[0]):
        _set_imported_setting(plan, "m4b_dashboard", "port", ports[0], "Dashboard port")
    if old.get("notifications", {}).get("enabled"):
        plan.skipped.append(
            "Review the legacy notification URL and event settings in Money4Band."
        )
    if "compose_config_common" in old or "resource_limits" in old:
        plan.skipped.append(
            "Legacy Compose definitions and resource limits use current Money4Band defaults."
        )


def plan_setup_import(
    source: str, content: str, user_config: dict[str, Any], app_config: dict[str, Any]
) -> SetupImportPlan:
    """Return a detached candidate and a credential-free description for review."""
    if source not in IMPORT_FORMATS:
        raise SetupImportError("Choose a supported import format.")
    if len(content) > MAX_IMPORT_CHARS or "\0" in content:
        raise SetupImportError("Expected a text configuration file under 256 KiB.")
    plan = SetupImportPlan(source, copy.deepcopy(user_config))
    apply_user_config_templates(plan.config, app_config)
    entries = _catalog_entries(app_config)
    existing = user_config.get("settings", {}).get("setup_completed") is True
    content = content.removeprefix(chr(0xFEFF))
    if source == "m4b-4.11":
        _import_legacy(content, plan, entries, existing)
    else:
        _import_assignments(content, plan, entries, existing)
    for name, reason in blocked_proxy_apps(proxy_plan(app_config, plan.config)).items():
        plan.skipped.append(f"Proxy deployment excludes {name}: {reason}.")
    return plan


def preview_setup_import(
    source: str,
    content: str,
    user_config_path: str,
    app_config_path: str,
    *,
    initial_config: dict[str, Any] | None = None,
) -> SetupImportPlan:
    """Plan an import against the current installation without saving it."""
    current = (
        load_json_config(user_config_path) if initial_config is None else initial_config
    )
    catalog = load_app_config_with_overlays(
        app_config_path, user_config_path=user_config_path
    )
    return plan_setup_import(source, content, current, catalog)


def apply_setup_import(
    source: str,
    content: str,
    user_config_path: str,
    app_config_path: str,
    *,
    initial_config: dict[str, Any] | None = None,
) -> SetupImportPlan:
    """Rebuild the plan against current settings, back up, and save it atomically."""
    with _save_lock:
        current = (
            load_json_config(user_config_path)
            if initial_config is None
            else initial_config
        )
        catalog = load_app_config_with_overlays(
            app_config_path, user_config_path=user_config_path
        )
        plan = plan_setup_import(source, content, current, catalog)
        if not plan.changes:
            raise SetupImportError("This import has no settings to save.")
        require_proxy_app(proxy_plan(catalog, plan.config))
        if any(app.get("enabled") for app in plan.config.get("apps", {}).values()):
            device = plan.config.setdefault("device_info", {})
            if not _valid_field(
                "device_name", device.get("device_name"), "yourDeviceName"
            ):
                device["device_name"] = "m4b-" + secrets.token_hex(4)
            plan.config.setdefault("settings", {})["setup_completed"] = True
        if initial_config is None:
            create_backup(user_config_path)
        elif not plan.config.get("resource_limits"):
            from money4band.system.detector import calculate_resource_limits

            calculate_resource_limits(
                plan.config, m4b_config=load_json_config(app_config_path)
            )
        write_json(plan.config, user_config_path, encrypt=True)
    return plan
