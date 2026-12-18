from __future__ import annotations

"""Centralised system information dashboard and DNS management."""

import ipaddress
import os
import shutil
from typing import Any

from colorama import Fore, Style, just_fix_windows_console

from money4band.core.dumper import write_json
from money4band.core.loader import (
    get_active_app_categories,
    get_category_entries,
    load_json_config,
    resolve_catalog_config,
    with_installed_version,
)
from money4band.core.mutation import InstallationBusyError, installation_mutation
from money4band.system import detector
from money4band.ui.cls import cls
from money4band.updater import UpdateCheckError, check_for_update

# ---------------------------------------------------------------------------
# DNS helpers: reference data (presets, modes) in m4b-config; user selection in user-config.
# ---------------------------------------------------------------------------


def _dns_section(m4b_config: dict[str, Any]) -> dict[str, Any]:
    """Return the ``system.dns`` section from *m4b_config*."""
    section: dict[str, Any] = m4b_config.get("system", {}).get("dns", {})
    return section


def get_dns_modes(m4b_config: dict[str, Any]) -> tuple[str, ...]:
    """Return the available DNS modes from config."""
    return tuple(_dns_section(m4b_config).get("available_modes", ()))


def get_dns_presets(m4b_config: dict[str, Any]) -> dict[str, list[str]]:
    """Return DNS presets from config."""
    return dict(_dns_section(m4b_config).get("presets", {}))


def get_default_servers(m4b_config: dict[str, Any]) -> list[str]:
    """Return the default DNS servers from config."""
    return list(_dns_section(m4b_config).get("default_servers", []))


def is_valid_ipv4(address: str) -> bool:
    """Return True if *address* is a valid IPv4 address."""
    try:
        ipaddress.IPv4Address(address)
        return True
    except (ipaddress.AddressValueError, ValueError):
        return False


def compose_regen_reminder() -> None:
    """Print a reminder to regenerate compose files after a config change."""
    print(
        f"\n{Fore.YELLOW}Compose files need regenerating for this change to take effect.{Style.RESET_ALL}"
    )
    print(
        f"  Use {Fore.CYAN}'Regenerate files from config'{Style.RESET_ALL} in the menu "
        f"or {Fore.CYAN}m4b generate{Style.RESET_ALL} from the CLI."
    )
    input(f"\nPress {Fore.CYAN}Enter{Style.RESET_ALL} to continue...")


def get_dns_config(user_config: dict[str, Any]) -> dict[str, Any]:
    """Return the active DNS mode and custom server list."""
    settings = user_config.get("settings", {})
    return {
        "mode": settings.get("dns_mode", "default"),
        "servers": settings.get("dns_servers", []),
    }


def set_dns_mode(
    m4b_config_path: str,
    user_config_path: str,
    mode: str,
    servers: list[str] | None = None,
) -> None:
    """Persist a DNS mode (and optional server list)."""
    m4b_cfg = load_json_config(m4b_config_path)
    valid_modes = get_dns_modes(m4b_cfg)
    if mode not in valid_modes:
        raise ValueError(
            f"Invalid DNS mode '{mode}'. Choose from: {', '.join(valid_modes)}"
        )
    if servers is not None:
        invalid = [s for s in servers if not is_valid_ipv4(s)]
        if invalid:
            raise ValueError(f"Invalid IPv4 address(es): {', '.join(invalid)}")
    usr = load_json_config(user_config_path)
    settings = usr.setdefault("settings", {})
    settings["dns_mode"] = mode
    if servers is not None:
        settings["dns_servers"] = servers
    else:
        presets = get_dns_presets(m4b_cfg)
        if mode in presets:
            settings["dns_servers"] = presets[mode]
    write_json(usr, user_config_path)


def show_dns_status(user_config: dict[str, Any]) -> None:
    """Print the current DNS configuration."""
    just_fix_windows_console()
    dns = get_dns_config(user_config)
    mode = dns.get("mode", "default")
    servers = dns.get("servers", [])
    print(f"\n{Fore.CYAN}DNS Configuration{Style.RESET_ALL}")
    print(f"  Mode:    {Fore.GREEN}{mode}{Style.RESET_ALL}")
    if mode == "custom":
        print(f"  Servers: {', '.join(servers)}")
    else:
        print("  Servers: (host default - Docker inherits from the host resolver)")


def show_dns_presets(m4b_config: dict[str, Any], user_config: dict[str, Any]) -> None:
    """Print available DNS presets and their server addresses."""
    just_fix_windows_console()
    presets = get_dns_presets(m4b_config)
    current_mode = get_dns_config(user_config).get("mode", "default")

    print(f"\n{Fore.CYAN}Available DNS presets:{Style.RESET_ALL}")
    print(f"  {'Preset':<22} {'Servers'}")
    print(f"  {'-' * 22} {'-' * 30}")
    marker = f" {Fore.GREEN}<- active{Style.RESET_ALL}"
    print(f"  {'default':<22} (host DNS){marker if current_mode == 'default' else ''}")
    for name, servers in presets.items():
        active = marker if name == current_mode else ""
        print(f"  {name:<22} {', '.join(servers)}{active}")
    print(
        f"  {'custom':<22} (specify with --servers){marker if current_mode == 'custom' else ''}"
    )


def dns_interactive(m4b_config_path: str, user_config_path: str) -> None:
    """Interactive DNS configuration prompt."""
    just_fix_windows_console()
    m4b_config = load_json_config(m4b_config_path)
    user_config = load_json_config(user_config_path)
    show_dns_status(user_config)

    presets = get_dns_presets(m4b_config)
    show_dns_presets(m4b_config, user_config)

    print(
        f"\n{Fore.YELLOW}Enter a preset name, custom IP addresses (comma-separated), "
        f"or press Enter for host DNS.{Style.RESET_ALL}"
    )

    while True:
        raw = input(f"{Fore.GREEN}DNS>{Style.RESET_ALL} ").strip()

        if not raw:
            set_dns_mode(m4b_config_path, user_config_path, "default")
            print(f"{Fore.GREEN}DNS set to host default.{Style.RESET_ALL}")
            break

        # Check if input matches a preset name
        if raw.lower() in presets or raw.lower() == "default":
            set_dns_mode(m4b_config_path, user_config_path, raw.lower())
            if raw.lower() == "default":
                print(f"{Fore.GREEN}DNS set to host default.{Style.RESET_ALL}")
            else:
                print(
                    f"{Fore.GREEN}DNS set to {raw.lower()}: "
                    f"{', '.join(presets[raw.lower()])}{Style.RESET_ALL}"
                )
            break

        # Otherwise treat as custom IP addresses
        servers = [s.strip() for s in raw.split(",") if s.strip()][:2]
        invalid = [s for s in servers if not is_valid_ipv4(s)]
        if invalid:
            print(
                f"  {Fore.RED}Invalid preset or IPv4 address(es): {', '.join(invalid)}{Style.RESET_ALL}"
            )
            continue

        set_dns_mode(m4b_config_path, user_config_path, "custom", servers)
        print(f"{Fore.GREEN}DNS set to custom: {', '.join(servers)}{Style.RESET_ALL}")
        break

    compose_regen_reminder()


# ---------------------------------------------------------------------------
# System info dashboard
# ---------------------------------------------------------------------------


def show_system_info(
    m4b_config: dict[str, Any],
    app_config: dict[str, Any],
    user_config: dict[str, Any],
) -> None:
    """Print a comprehensive system information dashboard."""
    just_fix_windows_console()

    # ---- Version & update ----
    version = m4b_config.get("project", {}).get("project_version", "?")
    try:
        new_version = check_for_update(m4b_config, raise_on_error=True)
    except UpdateCheckError as exc:
        update_str = f"{Fore.YELLOW}{exc}{Style.RESET_ALL}"
    else:
        update_str = (
            f"{Fore.YELLOW}v{new_version} available{Style.RESET_ALL}"
            if new_version
            else f"{Fore.GREEN}up to date{Style.RESET_ALL}"
        )

    # ---- OS & architecture ----
    device = user_config.get("device_info", {})
    os_type = device.get("os_type", "unknown")
    arch = device.get("detected_architecture", "unknown")
    dk_arch = device.get("detected_docker_arch", "unknown")
    dk_platform = m4b_config.get("system", {}).get(
        "default_docker_platform", "linux/amd64"
    )

    # ---- Resource profile ----
    active_profile = detector.get_active_profile(user_config)
    profile_def = detector.get_profile_definition(m4b_config, active_profile)
    try:
        total_mem, cores = detector.get_system_memory_and_cores()
    except Exception:
        total_mem, cores = 0, 0

    # ---- DNS ----
    dns = get_dns_config(user_config)
    dns_mode = dns.get("mode", "default")
    dns_servers = dns.get("servers", [])

    # ---- Apps ----
    apps_cfg = user_config.get("apps", {})
    available_apps = {
        entry["name"].lower()
        for category in get_active_app_categories(app_config)
        for entry in get_category_entries(app_config, category, runnable_only=True)
    }
    configured_apps = [
        name
        for name, cfg in apps_cfg.items()
        if isinstance(cfg, dict) and cfg.get("enabled", False)
    ]
    enabled_apps = [name for name in configured_apps if name in available_apps]
    unavailable_apps = [name for name in configured_apps if name not in available_apps]

    # ---- Proxy ----
    proxy = user_config.get("proxies", {})
    proxy_enabled = proxy.get("enabled", False)

    # ---- Watchtower ----
    wt = user_config.get("watchtower", {})
    wt_enabled = wt.get("enabled", True)

    # ---- Dashboard ----
    dash = user_config.get("m4b_dashboard", {})
    dash_enabled = dash.get("enabled", True)

    # ---- Docker availability ----
    docker_ok = shutil.which("docker") is not None
    docker_running = False
    multiarch = False
    if docker_ok:
        from money4band.docker.helper import (
            is_docker_daemon_running,
            is_multiarch_emulation_available,
        )

        docker_running = is_docker_daemon_running()
        if docker_running:
            multiarch = is_multiarch_emulation_available()

    # ---- Compose file ----
    from money4band.docker.compose_builder import get_compose_files

    compose_files = get_compose_files(".")

    # ---- Print ----
    w = 22  # label column width
    print(f"\n{Fore.CYAN}{'=' * 50}")
    print("  M4B System Information")
    print(f"{'=' * 50}{Style.RESET_ALL}")

    print(f"\n{Fore.CYAN}Version & Updates{Style.RESET_ALL}")
    print(f"  {'Version:':<{w}} {Fore.GREEN}v{version}{Style.RESET_ALL}")
    print(f"  {'Update:':<{w}} {update_str}")

    print(f"\n{Fore.CYAN}System{Style.RESET_ALL}")
    print(f"  {'OS:':<{w}} {os_type}")
    print(f"  {'Architecture:':<{w}} {arch}")
    print(f"  {'Docker arch:':<{w}} {dk_arch}")
    print(f"  {'Default platform:':<{w}} {dk_platform}")
    print(
        f"  {'Docker installed:':<{w}} {'yes' if docker_ok else f'{Fore.RED}no{Style.RESET_ALL}'}"
    )
    if docker_ok:
        print(
            f"  {'Docker running:':<{w}} {'yes' if docker_running else f'{Fore.RED}no{Style.RESET_ALL}'}"
        )
        print(f"  {'Multiarch (QEMU):':<{w}} {'yes' if multiarch else 'no'}")
        if multiarch:
            print(
                f"    {Fore.GREEN}-> Cross-arch apps run via QEMU emulation{Style.RESET_ALL}"
            )
        else:
            print(
                f"    {Fore.YELLOW}-> Native {dk_arch} only - "
                f"install QEMU/binfmt or launch Docker Desktop{Style.RESET_ALL}"
            )
    print(f"  {'Image preference:':<{w}} {dk_arch} (when app image supports it)")
    if total_mem:
        print(f"  {'RAM:':<{w}} {total_mem:.0f} MB")
        print(f"  {'CPU cores:':<{w}} {cores}")

    print(f"\n{Fore.CYAN}Resource Profile{Style.RESET_ALL}")
    print(f"  {'Active profile:':<{w}} {active_profile}")
    print(f"  {'Description:':<{w}} {profile_def.get('description', '')}")

    print(f"\n{Fore.CYAN}DNS{Style.RESET_ALL}")
    print(f"  {'Mode:':<{w}} {dns_mode}")
    if dns_mode == "custom":
        print(f"  {'Servers:':<{w}} {', '.join(dns_servers)}")
    else:
        print(f"  {'Servers:':<{w}} (host default)")

    print(f"\n{Fore.CYAN}Apps & Services{Style.RESET_ALL}")
    print(f"  {'Enabled apps:':<{w}} {len(enabled_apps)}/{len(available_apps)}")
    if enabled_apps:
        print(f"  {'Active:':<{w}} {', '.join(enabled_apps)}")
    if unavailable_apps:
        print(f"  {'Saved, unavailable:':<{w}} {', '.join(unavailable_apps)}")
    print(f"  {'Proxy:':<{w}} {'enabled' if proxy_enabled else 'disabled'}")
    print(f"  {'Watchtower:':<{w}} {'enabled' if wt_enabled else 'disabled'}")
    print(f"  {'Dashboard:':<{w}} {'enabled' if dash_enabled else 'disabled'}")

    print(f"\n{Fore.CYAN}Compose{Style.RESET_ALL}")
    if compose_files:
        for cf in compose_files:
            print(f"  {'File:':<{w}} {os.path.basename(cf)}")
    else:
        print(f"  {'File:':<{w}} (not generated yet - run `m4b generate`)")

    print()


# ---------------------------------------------------------------------------
# Interactive update check
# ---------------------------------------------------------------------------


def update_installation(
    m4b_config: dict[str, Any],
    *,
    version: str | None = None,
    force: bool = False,
    base_dir: str | None = None,
) -> bool:
    from money4band.updater import apply_update, check_for_update

    m4b_config = with_installed_version(m4b_config, base_dir=base_dir)
    try:
        new_version = version or check_for_update(m4b_config, raise_on_error=True)
    except UpdateCheckError as exc:
        print(f"{Fore.YELLOW}{exc}{Style.RESET_ALL}")
        return False

    if not new_version:
        print(f"{Fore.GREEN}M4B is up to date.{Style.RESET_ALL}")
        return True

    current = m4b_config.get("project", {}).get("project_version", "?")
    print(
        f"{Fore.YELLOW}Update available: v{current} -> v{new_version}{Style.RESET_ALL}"
    )

    if not force:
        from money4band.ui.prompt import ask_question_yn

        if not ask_question_yn("Apply update now?", default=False):
            print("Update cancelled.")
            return True

    print(f"{Fore.CYAN}Applying update to v{new_version}...{Style.RESET_ALL}")
    if apply_update(new_version):
        print(
            f"{Fore.GREEN}Updated to v{new_version}. "
            f"Please restart M4B.{Style.RESET_ALL}"
        )
        return True

    print(f"{Fore.RED}Update failed. See logs for details.{Style.RESET_ALL}")
    return False


def show_update_menu(m4b_config: dict[str, Any]) -> None:
    import re

    from money4band.ui.prompt import pause

    while True:
        print("\n1. Check for the latest stable release")
        print("2. Install a specific release (upgrade or rollback)")
        choice = input("Select an update action or press Enter to return: ").strip()
        if not choice:
            return

        version = None
        if choice == "2":
            entered = input(
                "Release version (e.g. 5.1.2) or Enter to go back: "
            ).strip()
            if not entered:
                continue
            if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", entered):
                print("Choose a stable release version such as 5.1.2.")
                continue
            version = entered.removeprefix("v")
        elif choice != "1":
            print("Choose 1, 2 or Enter.")
            continue

        update_installation(m4b_config, version=version)
        pause("Press Enter to return to System Info.")
        return


# ---------------------------------------------------------------------------
# Menu / module entry point
# ---------------------------------------------------------------------------


def main(
    app_config_path: str,
    m4b_config_path: str,
    user_config_path: str,
) -> None:
    """Entry point when invoked from the interactive menu or module loader."""
    while True:
        cls()
        m4b_config = with_installed_version(load_json_config(m4b_config_path))
        app_config = resolve_catalog_config(app_config_path, user_config_path)
        user_config = load_json_config(user_config_path)

        show_system_info(m4b_config, app_config, user_config)

        print(
            f"\n  {Fore.CYAN}u{Style.RESET_ALL} Check for updates  |  "
            f"{Fore.CYAN}d{Style.RESET_ALL} DNS settings  |  "
            f"{Fore.CYAN}b{Style.RESET_ALL} Back"
        )
        choice = input("Select: ").strip().lower()
        if choice == "u":
            try:
                with installation_mutation(user_config_path):
                    show_update_menu(m4b_config)
            except InstallationBusyError as exc:
                print(exc)
        elif choice == "d":
            dns_interactive(m4b_config_path, user_config_path)
        else:
            break
