from __future__ import annotations

"""Auto-generate app tables in README.md and docs/APPS.md from m4b-config.json."""

import json
import logging
import re
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import quote

from money4band.apps.links import (
    app_referral_code,
    primary_app_link,
)
from money4band.core.loader import get_all_app_categories, get_category_entries

logger = logging.getLogger(__name__)

# Marker comments used to delimit auto-generated sections
_BEGIN_MARKER = "<!-- BEGIN:APPS_TABLE -->"
_END_MARKER = "<!-- END:APPS_TABLE -->"

# Category -> display order (lower = first)
_CATEGORY_ORDER = {"supported": 0, "standalone": 1, "newcomers": 2, "deprecated": 3}

# Status -> ASCII tag (lifecycle state inside its source)
_STATUS_EMOJI: dict[str, str] = {
    "active": "[ok]",
    "unstable": "[!]",
    "candidate": "[soon]",
    "deprecated": "[x]",
    "discontinued": "[x]",
    "retired": "[x]",
    "standalone": "[native]",
}

# Per-source row indicator used in the unified README table.
# Category overrides source for the "needs attention" buckets.
_SOURCE_EMOJI: dict[str, str] = {
    "builtin": "[ok]",
    "core": "[ok]",  # ships in core, works out-of-box
    "community": "[com]",  # needs `m4b catalog sources enable community`
    "openpassivehub": "[new]",  # newcomer, no Docker yet
}


def _row_indicator(source: str, category: str) -> str:
    """ASCII tag shown in the README ``Type`` column for an entry."""
    if category == "deprecated":
        return "[x]"
    if category == "newcomers":
        return "[new]"
    if category == "standalone":
        return "[native]"
    return _SOURCE_EMOJI.get(source, "-")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _bool_md(val: Any) -> str:
    """Convert a boolean-ish value to a markdown icon."""
    if val is True:
        return "[ok]"
    if val is False:
        return "[x]"
    return "-"


def _effective_status(category: str, details: dict[str, Any]) -> str:
    """Derive display status from category + app_details.status."""
    if category == "deprecated":
        return str(details.get("status", "deprecated"))
    if category == "newcomers":
        return "candidate"
    if category == "standalone":
        return "standalone"
    return str(details.get("status", "active"))


def _format_devices(val: Any) -> str:
    """Format a device limit value for markdown."""
    if val is None or str(val).lower() in ("undocumented", "unknown", "n/a"):
        return "-"
    if isinstance(val, int):
        if val == -1:
            return "unlimited"  # unlimited
        return str(val)
    s = str(val).lower()
    if s == "unlimited":
        return "Unlimited"
    return str(val)


def _format_payout(methods: list[str] | None) -> str:
    if not methods:
        return "-"
    cleaned = [
        m
        for m in methods
        if m.lower() not in ("undocumented", "unknown", "n/a", "none")
    ]
    if not cleaned:
        return "-"
    return ", ".join(cleaned)


def _format_earnings(val: str | None) -> str:
    if not val:
        return "-"
    low = val.lower().strip()
    if low in ("n/a", "unknown", "undocumented") or low.startswith("unknown"):
        return "-"
    return f"${val}"


def merge_documentation_catalog(
    app_config: dict[str, Any], snapshot_path: Path, *, core_only: bool = False
) -> dict[str, Any]:
    """Add the checked-in documentation entries without changing the runtime catalog."""
    combined = deepcopy(app_config)
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    seen = {
        entry["name"].casefold()
        for category in _CATEGORY_ORDER
        for entry in get_category_entries(combined, category)
    }
    sources = (
        ("standalone",) if core_only else ("standalone", "community", "openpassivehub")
    )
    for source in sources:
        for category, entries in snapshot[source].items():
            target = combined.setdefault(category, {"active": False, "entries": []})
            for entry in entries:
                key = entry["name"].casefold()
                if key not in seen:
                    target["entries"].append({**entry, "_source": source})
                    seen.add(key)
    return combined


def _collect_apps(app_config: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect all apps with metadata, sorted by category order then config order.

    Each catalog entry may carry an optional ``_source`` field (set by
    the multi-source merger in ``scripts/update_tables.py``) identifying
    which repo it came from (``"core"``, ``"community"``,
    ``"openpassivehub"``). Entries without it default to ``"core"``.
    """
    apps: list[dict[str, Any]] = []
    for cat in get_all_app_categories(app_config):
        if cat not in _CATEGORY_ORDER:
            continue
        order = _CATEGORY_ORDER.get(cat, 99)
        for entry in get_category_entries(app_config, cat):
            details = entry.get("app_details", {})
            raw_link = primary_app_link(entry)
            primary_link = quote(raw_link, safe=":/?#[]@!$&'*+,;=%")
            referrals = entry.get("referrals") or []
            first_referral = (
                referrals[0]
                if isinstance(referrals, list)
                and referrals
                and isinstance(referrals[0], dict)
                else {}
            )
            is_referral = bool(
                raw_link
                and raw_link == first_referral.get("url")
                and raw_link != details.get("official_url")
            )
            source = entry.get("_source", "core")
            apps.append(
                {
                    "entry": entry,
                    "details": details,
                    "category": cat,
                    "order": order,
                    "name": str(details.get("official_name", entry.get("name", "?")))
                    .replace("|", r"\|")
                    .replace("[", r"\[")
                    .replace("]", r"\]")
                    .replace("\n", " "),
                    "link": primary_link,
                    "referral": is_referral,
                    "status": _effective_status(cat, details),
                    "source": source,
                    "indicator": _row_indicator(source, cat),
                }
            )
    apps.sort(key=lambda a: (a["order"], a["name"].lower()))
    return apps


# ---------------------------------------------------------------------------
# README table: app name and setup path
# ---------------------------------------------------------------------------


def _format_app_name(
    name: str, link: str, code: str | None = None, *, referral: bool = False
) -> str:
    label = f"[**{name}**]({link})" if link else f"**{name}**"
    if referral:
        label += " (referral link)"
    if code:
        escaped = code.replace("|", r"\|").replace("`", "&#96;").replace("\n", " ")
        label += f" (code: `{escaped}`)"
    return label


def generate_readme_table(app_config: dict[str, Any]) -> str:
    """Show every listed app and how a reader can run it."""
    apps = _collect_apps(app_config)

    availability = {
        "[ok]": "Built into Money4Band",
        "[com]": "Optional community catalog",
        "[native]": "Standalone install",
        "[new]": "Candidate (see app directory)",
        "[x]": "Archived",
    }
    lines = ["| App | How to run it |", "| --- | --- |"]

    for app in apps:
        app_cell = _format_app_name(
            app["name"],
            app["link"],
            app_referral_code(app["entry"]),
            referral=app["referral"],
        )
        how_to_run = availability.get(app["indicator"], "See app directory")
        lines.append(f"| {app_cell} | {how_to_run} |")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# APPS.md table: full detail
# ---------------------------------------------------------------------------


def generate_apps_md_table(app_config: dict[str, Any]) -> str:
    """Generate the full app-details markdown table for docs/APPS.md."""
    apps = _collect_apps(app_config)

    lines = [
        "| Type | App | M4B Status | Residential | VPS/DC | Devices/Account | Devices/IP | Payout Methods | Est. Monthly (USD) |",
        "|:----:|-----|:----------:|:-----------:|:------:|:---------------:|:----------:|----------------|:------------------:|",
    ]

    for app in apps:
        details = app["details"]
        ip = details.get("ip_policy", {})
        earnings = details.get("earnings", {})
        limits = details.get("device_limits", {})
        link = app["link"]
        app_cell = _format_app_name(
            app["name"], link, app_referral_code(app["entry"]), referral=app["referral"]
        )

        status_emoji = _STATUS_EMOJI.get(app["status"], "-")
        resi = _bool_md(ip.get("residential"))
        dc = _bool_md(ip.get("datacenter"))
        dev_acct = _format_devices(limits.get("max_devices_per_account"))
        dev_ip = _format_devices(limits.get("max_devices_per_ip"))
        payout = _format_payout(earnings.get("payout_methods")).replace("|", r"\|")
        est = _format_earnings(earnings.get("avg_monthly_residential_usd"))

        lines.append(
            f"| {app['indicator']} | {app_cell} | {status_emoji} | {resi} | {dc} "
            f"| {dev_acct} | {dev_ip} | {payout} | {est} |"
        )

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# File updaters (marker-based section replacement)
# ---------------------------------------------------------------------------


def _replace_between_markers(text: str, new_content: str) -> str | None:
    """Replace content between BEGIN/END markers. Returns None if markers not found."""
    pattern = re.compile(
        re.escape(_BEGIN_MARKER) + r"\n.*?\n" + re.escape(_END_MARKER),
        re.DOTALL,
    )
    replacement = f"{_BEGIN_MARKER}\n{new_content}\n{_END_MARKER}"
    result, count = pattern.subn(replacement, text)
    if count == 0:
        return None
    return result


def update_readme(
    app_config: dict[str, Any], readme_path: str | Path, *, check: bool = False
) -> bool:
    """Regenerate the apps table in README.md between markers. Returns True on success."""
    path = Path(readme_path)
    if not path.exists():
        logger.error("README not found: %s", path)
        return False

    text = path.read_text(encoding="utf-8")
    table = generate_readme_table(app_config)
    updated = _replace_between_markers(text, table)
    if updated is None:
        logger.warning(
            "Markers %s / %s not found in %s", _BEGIN_MARKER, _END_MARKER, path
        )
        return False

    app_count = len(_collect_apps(app_config))
    updated = re.sub(
        r"\*\*\d+\+?\s+apps?\*\*\s+tracked",
        f"**{app_count} apps** tracked",
        updated,
    )
    if check:
        return updated == text
    if updated != text:
        path.write_text(updated, encoding="utf-8", newline="\n")

    logger.info("README updated: %s (%d apps)", path, app_count)
    return True


def update_apps_md(
    app_config: dict[str, Any], apps_md_path: str | Path, *, check: bool = False
) -> bool:
    """Regenerate the app table in docs/APPS.md between markers. Returns True on success."""
    path = Path(apps_md_path)
    if not path.exists():
        logger.error("APPS.md not found: %s", path)
        return False

    text = path.read_text(encoding="utf-8")
    table = generate_apps_md_table(app_config)
    updated = _replace_between_markers(text, table)
    if updated is None:
        logger.warning(
            "Markers %s / %s not found in %s", _BEGIN_MARKER, _END_MARKER, path
        )
        return False

    if check:
        return updated == text
    if updated != text:
        path.write_text(updated, encoding="utf-8", newline="\n")
    logger.info("APPS.md updated: %s", path)
    return True
