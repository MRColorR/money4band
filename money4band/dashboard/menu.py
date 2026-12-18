"""Interactive menu handler for Dashboard Management."""

from __future__ import annotations

import logging
import os
import time

from colorama import Fore, Style

from money4band.core.loader import load_json_config
from money4band.core.mutation import InstallationBusyError, installation_mutation
from money4band.core.paths import install_dir as _install_root
from money4band.ui.cls import cls

logger = logging.getLogger(__name__)

_BASE_DIR = str(_install_root())
_DEFAULT_PORT = 8088


def _config_dir_from_user_cfg(user_config_path: str) -> str:
    return os.path.dirname(user_config_path)


def _get_port(user_config_path: str) -> int:
    try:
        cfg = load_json_config(user_config_path)
        return int(cfg.get("m4b_dashboard", {}).get("port", _DEFAULT_PORT))
    except Exception:  # noqa: BLE001
        return _DEFAULT_PORT


# ------------------------------------------------------------------
# Sub-menu actions
# ------------------------------------------------------------------


def _launch_dashboard(
    config_dir: str,
    *,
    host: str,
    port: int,
    user_file: str,
    m4b_file: str,
) -> bool:
    from money4band.api.server import configure, find_dashboard_port
    from money4band.dashboard.setup import (
        dashboard_mode,
        ensure_api_key_on_disk,
        print_dashboard_status,
        read_dashboard_binding,
        read_dashboard_pid,
        regenerate_api_key_on_disk,
        spawn_dashboard_background,
        write_dashboard_owner,
    )

    configure(config_dir, base_dir=_BASE_DIR, user_file=user_file, m4b_file=m4b_file)
    key = ensure_api_key_on_disk(config_dir, user_file=user_file)
    if dashboard_mode(host) == "web-exposed" and not key:
        if not regenerate_api_key_on_disk(config_dir, user_file=user_file):
            print("Could not save an API key. Dashboard exposure was canceled.")
            return False

    try:
        port = find_dashboard_port(port, host=host)
        pid = spawn_dashboard_background(
            config_dir,
            _BASE_DIR,
            host=host,
            port=port,
            user_file=user_file,
            m4b_file=m4b_file,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Could not start Dashboard + API: {exc}")
        return False

    print("Waiting for Dashboard + API to start...", flush=True)
    for _ in range(40):
        if read_dashboard_pid(config_dir) != pid:
            break
        binding = read_dashboard_binding(config_dir, pid, live_only=True)
        if binding:
            write_dashboard_owner(
                config_dir, "manual", pid=pid, host=binding[0], port=binding[1]
            )
            print_dashboard_status(config_dir, user_file=user_file)
            if dashboard_mode(binding[0]) == "web-exposed":
                print(
                    "From another device, use this machine's IP address and the API key."
                )
            return True
        time.sleep(0.2)

    print("Dashboard + API could not confirm its listener.")
    if read_dashboard_pid(config_dir) == pid:
        _action_stop(config_dir)
    return False


def _action_stop(config_dir: str) -> bool:
    from money4band.dashboard.setup import stop_dashboard_with_status

    return stop_dashboard_with_status(config_dir)


def _switch_dashboard_mode(
    config_dir: str,
    port: int,
    *,
    host: str | None,
    user_file: str,
    m4b_file: str,
) -> None:
    from money4band.dashboard.setup import (
        dashboard_mode,
        print_dashboard_status,
        read_dashboard_binding,
        read_dashboard_owner,
        read_dashboard_pid,
    )
    from money4band.ui.prompt import ask_question_yn

    with installation_mutation(os.path.join(config_dir, user_file)):
        pid = read_dashboard_pid(config_dir)
        previous = read_dashboard_binding(config_dir, pid) if pid else None
        previous_owner = read_dashboard_owner(config_dir) if pid else None

        if host is None:
            # Restart keeps the current bind; only an explicit mode choice can change it.
            if pid and previous is None:
                print(
                    "The current binding is unknown. Choose local-only or web-exposed."
                )
                return
            host = previous[0] if previous else "127.0.0.1"
        elif previous and dashboard_mode(previous[0]) == dashboard_mode(host):
            if previous_owner == "manual":
                print_dashboard_status(config_dir, user_file=user_file)
                return
            # Recreate an auto-started dashboard as a persistent background process.

        if dashboard_mode(host) == "web-exposed" and not ask_question_yn(
            "Expose Dashboard + API to the network? Remote access uses the dashboard API key",
            default=False,
        ):
            return

        if pid and not _action_stop(config_dir):
            return

        if _launch_dashboard(
            config_dir,
            host=host,
            port=previous[1] if previous else port,
            user_file=user_file,
            m4b_file=m4b_file,
        ):
            return

        if previous and read_dashboard_pid(config_dir) in (None, pid):
            print("Trying to restore the previous dashboard binding.")
            if not _launch_dashboard(
                config_dir,
                host=previous[0],
                port=previous[1],
                user_file=user_file,
                m4b_file=m4b_file,
            ):
                print("The previous dashboard could not be restored.")
            elif previous_owner == "auto":
                from money4band.dashboard.setup import restore_auto_dashboard_ownership

                restore_auto_dashboard_ownership(config_dir)


def _action_start_background(
    config_dir: str,
    port: int,
    *,
    user_file: str = "user-config.json",
    m4b_file: str = "m4b-config.json",
) -> None:
    _switch_dashboard_mode(
        config_dir, port, host="127.0.0.1", user_file=user_file, m4b_file=m4b_file
    )


def _action_restart(
    config_dir: str,
    port: int,
    *,
    user_file: str = "user-config.json",
    m4b_file: str = "m4b-config.json",
) -> None:
    _switch_dashboard_mode(
        config_dir, port, host=None, user_file=user_file, m4b_file=m4b_file
    )


def _action_start_background_web(
    config_dir: str,
    port: int,
    *,
    user_file: str = "user-config.json",
    m4b_file: str = "m4b-config.json",
) -> None:
    host = "0.0.0.0"  # noqa: S104 # nosec B104
    _switch_dashboard_mode(
        config_dir, port, host=host, user_file=user_file, m4b_file=m4b_file
    )


def _action_show_key(config_dir: str, *, user_file: str = "user-config.json") -> None:
    from money4band.dashboard.setup import ensure_api_key_on_disk

    key = ensure_api_key_on_disk(config_dir, user_file=user_file)
    if key:
        print(f"{Fore.CYAN}Dashboard API key:{Style.RESET_ALL} {key}")
    else:
        print(f"{Fore.YELLOW}No API key configured.{Style.RESET_ALL}")


def _action_regenerate_key(
    config_dir: str, *, user_file: str = "user-config.json"
) -> None:
    from money4band.dashboard.setup import regenerate_api_key_on_disk

    new_key = regenerate_api_key_on_disk(config_dir, user_file=user_file)
    if new_key:
        print(f"{Fore.GREEN}New API key:{Style.RESET_ALL} {new_key}")
        print(
            f"{Fore.YELLOW}If the Dashboard + API is running, the previous key stays valid "
            "until restart. Select Restart Dashboard + API to activate the new key."
            f"{Style.RESET_ALL}"
        )
    else:
        print(f"{Fore.RED}Failed to regenerate API key.{Style.RESET_ALL}")


def _action_toggle_autostart(
    config_dir: str, *, user_file: str = "user-config.json"
) -> None:
    from money4band.dashboard.setup import set_dashboard_state

    user_cfg_path = os.path.join(config_dir, user_file)
    with installation_mutation(user_cfg_path):
        try:
            cfg = load_json_config(user_cfg_path)
            currently_enabled = cfg.get("m4b_dashboard", {}).get("enabled", True)
        except Exception:  # noqa: BLE001
            currently_enabled = True

        new_state = not currently_enabled
        set_dashboard_state(config_dir, enabled=new_state, user_file=user_file)
    label = f"{Fore.GREEN}enabled" if new_state else f"{Fore.YELLOW}disabled"
    print(f"Dashboard + API auto-start {label}.{Style.RESET_ALL}")


# ------------------------------------------------------------------
# Interactive sub-menu
# ------------------------------------------------------------------

_MENU_ITEMS = [
    ("Start Dashboard + API (local-only, background)", "local"),
    ("Start Dashboard + API (web-exposed, background)", "web"),
    ("Stop Dashboard + API", "stop"),
    ("Restart Dashboard + API", "restart"),
    ("Toggle auto-start on M4B launch", "toggle_autostart"),
    ("Dashboard + API status", "status"),
    ("Show API key", "show_key"),
    ("Regenerate API key", "regen_key"),
]


def _dashboard_menu(
    config_dir: str,
    port: int,
    *,
    user_file: str = "user-config.json",
    m4b_file: str = "m4b-config.json",
) -> None:
    while True:
        cls()
        print(
            f"{Fore.GREEN}----------------------------------------------{Style.RESET_ALL}"
        )
        print(f"{Fore.CYAN}Dashboard + API Management{Style.RESET_ALL}")
        print(
            f"{Fore.GREEN}----------------------------------------------{Style.RESET_ALL}"
        )
        from money4band.dashboard.setup import print_dashboard_status

        print_dashboard_status(config_dir, user_file=user_file)
        print(
            f"{Fore.GREEN}----------------------------------------------{Style.RESET_ALL}"
        )
        for i, (label, _) in enumerate(_MENU_ITEMS, 1):
            print(f"  {i}. {label}")
        print(f"\n  {Fore.CYAN}b{Style.RESET_ALL} Back")

        choice = input("\nSelect: ").strip().lower()

        if choice == "b":
            return

        try:
            idx = int(choice) - 1
        except ValueError:
            print(f"{Fore.YELLOW}Invalid selection.{Style.RESET_ALL}")
            time.sleep(1)
            continue

        if idx < 0 or idx >= len(_MENU_ITEMS):
            print(f"{Fore.YELLOW}Invalid selection.{Style.RESET_ALL}")
            time.sleep(1)
            continue

        action = _MENU_ITEMS[idx][1]

        try:
            if action == "local":
                _action_start_background(
                    config_dir, port, user_file=user_file, m4b_file=m4b_file
                )
                input("\nPress Enter to go back...")
            elif action == "web":
                _action_start_background_web(
                    config_dir, port, user_file=user_file, m4b_file=m4b_file
                )
                input("\nPress Enter to go back...")
            elif action == "stop":
                _action_stop(config_dir)
                input("\nPress Enter to go back...")
            elif action == "restart":
                _action_restart(
                    config_dir, port, user_file=user_file, m4b_file=m4b_file
                )
                input("\nPress Enter to go back...")
            elif action == "toggle_autostart":
                _action_toggle_autostart(config_dir, user_file=user_file)
                input("\nPress Enter to go back...")
            elif action == "status":
                print_dashboard_status(config_dir, user_file=user_file)
                input("\nPress Enter to go back...")
            elif action == "show_key":
                _action_show_key(config_dir, user_file=user_file)
                input("\nPress Enter to go back...")
            elif action == "regen_key":
                _action_regenerate_key(config_dir, user_file=user_file)
                input("\nPress Enter to go back...")
        except InstallationBusyError as exc:
            print(exc)
            input("\nPress Enter to go back...")


def main(app_config_path: str, m4b_config_path: str, user_config_path: str) -> None:
    """Entry point called by the interactive menu dispatcher."""
    config_dir = _config_dir_from_user_cfg(user_config_path)
    port = _get_port(user_config_path)
    _dashboard_menu(
        config_dir,
        port,
        user_file=os.path.abspath(user_config_path),
        m4b_file=os.path.abspath(m4b_config_path),
    )
